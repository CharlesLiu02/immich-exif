import json
from pathlib import Path

import pytest

from src.immich_client import ImmichApiClient, ImmichApiError

FIXTURES = Path(__file__).parent / "fixtures"


class FakeImmich:
    """Minimal Immich v2/v3 album + metadata-search API fake.

    `members[(album_id, visibility)]` lists asset IDs; search results are paged
    with `nextPage` exactly like Immich (string page number, null at the end).
    """

    def __init__(self, albums, members, assets=None, page_total_is_item_count=True):
        self.albums = albums
        self.album_responses: list | None = None
        self.members = members
        self.assets = assets or []
        self.page_total_is_item_count = page_total_is_item_count
        self.calls = []

    def _page(self, ids, page, size):
        start = (page - 1) * size
        chunk = ids[start:start + size]
        has_next = start + size < len(ids)
        return {
            "albums": {"total": 0, "count": 0, "items": [], "facets": []},
            "assets": {
                "total": len(chunk),
                "count": len(chunk),
                "items": [{"id": asset_id} for asset_id in chunk],
                "facets": [],
                "nextPage": str(page + 1) if has_next else None,
            },
        }

    def __call__(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint, kwargs))
        if method == "GET" and endpoint == "/api/albums":
            if self.album_responses:
                return self.album_responses.pop(0)
            return self.albums
        if method == "POST" and endpoint == "/api/search/metadata":
            body = kwargs["json"]
            page, size = body["page"], body["size"]
            if "albumIds" in body:
                (album_id,) = body["albumIds"]
                ids = self.members.get((album_id, body["visibility"]), [])
            else:
                ids = self.assets
            return self._page(ids, page, size)
        raise AssertionError(f"unexpected request {method} {endpoint}")


def make_client(monkeypatch, fake):
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    monkeypatch.setattr(client, "_make_request", fake)
    return client


@pytest.mark.parametrize("fixture", ["immich-2.7.5-albums-list.json", "immich-3.4.3-albums-list.json"])
def test_album_map_uses_member_search_on_v2_and_v3_shapes(monkeypatch, fixture):
    summaries = json.loads((FIXTURES / fixture).read_text())
    fake = FakeImmich(
        summaries,
        {
            ("album-one", "timeline"): ["asset-a"],
            ("album-one", "archive"): ["asset-b"],
            ("album-two", "timeline"): ["asset-a"],
        },
    )
    result = make_client(monkeypatch, fake).build_asset_album_map()
    assert result.album_count == 2
    assert result.asset_albums == {
        "asset-a": ["Family", "Summer"],
        "asset-b": ["Summer"],
    }
    album_lists = [call for call in fake.calls if call[1] == "/api/albums"]
    # Before + after snapshot, owned albums only on both API versions.
    assert len(album_lists) == 2
    assert all(call[2]["params"] == {"isOwned": "true"} for call in album_lists)
    searches = [call[2]["json"] for call in fake.calls if call[1] == "/api/search/metadata"]
    assert {(body["albumIds"][0], body["visibility"]) for body in searches} == {
        ("album-one", "timeline"), ("album-one", "archive"),
        ("album-two", "timeline"), ("album-two", "archive"),
    }
    # The v3-removed album-detail endpoint is never called.
    assert not any(call[1].startswith("/api/albums/") for call in fake.calls)


def test_album_member_search_paginates_with_next_page(monkeypatch):
    ids = [f"asset-{n:04d}" for n in range(2500)]
    albums = [{"id": "big", "albumName": "Big", "assetCount": 2500}]
    fake = FakeImmich(albums, {("big", "timeline"): ids})
    result = make_client(monkeypatch, fake).build_asset_album_map()
    assert len(result.asset_albums) == 2500
    timeline_pages = [
        call[2]["json"]["page"] for call in fake.calls
        if call[1] == "/api/search/metadata" and call[2]["json"]["visibility"] == "timeline"
    ]
    assert timeline_pages == [1, 2, 3]


def test_album_member_count_mismatch_fails_closed(monkeypatch):
    albums = [{"id": "album-one", "albumName": "Summer", "assetCount": 2}]
    fake = FakeImmich(albums, {("album-one", "timeline"): ["asset-a"]})
    with pytest.raises(ImmichApiError, match="assetCount=2"):
        make_client(monkeypatch, fake).build_asset_album_map()


def test_album_member_duplicates_fail_closed(monkeypatch):
    albums = [{"id": "album-one", "albumName": "Summer", "assetCount": 2}]
    fake = FakeImmich(
        albums,
        {("album-one", "timeline"): ["asset-a"], ("album-one", "archive"): ["asset-a"]},
    )
    with pytest.raises(ImmichApiError, match="duplicate assets"):
        make_client(monkeypatch, fake).build_asset_album_map()


@pytest.mark.parametrize("bad_count", [None, "2", True, -1, 1.5])
def test_invalid_album_asset_count_fails_closed(monkeypatch, bad_count):
    albums = [{"id": "album-one", "albumName": "Summer", "assetCount": bad_count}]
    fake = FakeImmich(albums, {})
    with pytest.raises(ImmichApiError, match="invalid assetCount"):
        make_client(monkeypatch, fake).build_asset_album_map()


def test_duplicate_album_ids_fail_closed(monkeypatch):
    albums = [
        {"id": "album-one", "albumName": "Summer", "assetCount": 0},
        {"id": "album-one", "albumName": "Summer", "assetCount": 0},
    ]
    with pytest.raises(ImmichApiError, match="duplicate id"):
        make_client(monkeypatch, FakeImmich(albums, {})).build_asset_album_map()


@pytest.mark.parametrize(
    "after",
    [
        [{"id": "album-one", "albumName": "Renamed", "assetCount": 1}],
        [{"id": "album-one", "albumName": "Summer", "assetCount": 2}],
        [],
        [
            {"id": "album-one", "albumName": "Summer", "assetCount": 1},
            {"id": "album-new", "albumName": "New", "assetCount": 0},
        ],
    ],
)
def test_album_list_changing_during_scan_fails_closed(monkeypatch, after):
    before = [{"id": "album-one", "albumName": "Summer", "assetCount": 1}]
    fake = FakeImmich(before, {("album-one", "timeline"): ["asset-a"]})
    fake.album_responses = [before, after]
    with pytest.raises(ImmichApiError, match="changed during album-map scan"):
        make_client(monkeypatch, fake).build_asset_album_map()


def test_asset_scan_sends_timeline_visibility_and_follows_next_page(monkeypatch):
    # 251 pages: the old `total`-as-page-count logic stopped once page >= 250.
    ids = [f"asset-{n:05d}" for n in range(250 * 250 + 7)]
    fake = FakeImmich([], {}, assets=ids)
    client = make_client(monkeypatch, fake)
    seen = [item["id"] for batch in client.get_all_assets_paginated("2026-01-01T00:00:00.000Z") for item in batch]
    assert seen == ids
    searches = [call[2]["json"] for call in fake.calls if call[1] == "/api/search/metadata"]
    assert [body["page"] for body in searches] == list(range(1, 252))
    assert all(body["visibility"] == "timeline" for body in searches)
    assert all(body["size"] == 250 for body in searches)
    assert all(body["updatedAfter"] == "2026-01-01T00:00:00.000Z" for body in searches)


def test_asset_scan_stops_without_extra_request_when_next_page_is_null(monkeypatch):
    fake = FakeImmich([], {}, assets=["a", "b"])
    client = make_client(monkeypatch, fake)
    assert [item["id"] for batch in client.get_all_assets_paginated() for item in batch] == ["a", "b"]
    assert len(fake.calls) == 1


def test_asset_scan_empty_result_yields_nothing(monkeypatch):
    fake = FakeImmich([], {}, assets=[])
    assert list(make_client(monkeypatch, fake).get_all_assets_paginated()) == []


def _single_page(items, next_page):
    return {"assets": {"total": len(items), "count": len(items), "items": items, "nextPage": next_page}}


@pytest.mark.parametrize(
    "response, match",
    [
        (_single_page([{"id": "a"}], "3"), "unexpected nextPage"),
        (_single_page([{"id": "a"}], 2), None),
        (_single_page([], "2"), "empty page"),
        (_single_page([{"no": "id"}], None), "without id"),
        (_single_page(["a"], None), "without id"),
        ({"assets": {"items": "nope", "nextPage": None}}, "must be a list"),
        ({"albums": {}}, "missing assets object"),
        ([], "must be an object"),
    ],
)
def test_malformed_search_pages_fail_closed(monkeypatch, response, match):
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    responses = [response, _single_page([{"id": "b"}], None)]
    monkeypatch.setattr(client, "_make_request", lambda *args, **kwargs: responses.pop(0))
    if match is None:
        # Integer nextPage is accepted (compared as text) and pagination continues.
        assert [i["id"] for batch in client.get_all_assets_paginated() for i in batch] == ["a", "b"]
        return
    with pytest.raises(ImmichApiError, match=match):
        list(client.get_all_assets_paginated())


def test_album_list_must_be_list_of_objects(monkeypatch):
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    monkeypatch.setattr(client, "_make_request", lambda *args, **kwargs: {"albums": []})
    with pytest.raises(ImmichApiError, match="must be a list"):
        client.get_all_albums()
    monkeypatch.setattr(client, "_make_request", lambda *args, **kwargs: ["x"])
    with pytest.raises(ImmichApiError, match="non-object"):
        client.get_all_albums()
