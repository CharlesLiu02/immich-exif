import json
from pathlib import Path

import pytest

from src.immich_client import ImmichApiClient, ImmichApiError

FIXTURES = Path(__file__).parent / "fixtures"


def test_immich_2_7_list_assets_are_summaries_and_details_are_fetched(monkeypatch):
    summaries = json.loads((FIXTURES / "immich-2.7.5-albums-list.json").read_text())
    details = {
        "album-one": {
            **summaries[0],
            "assets": [{"id": "asset-a"}, {"id": "asset-b"}],
        },
        "album-two": {
            **summaries[1],
            "assets": [{"id": "asset-a"}],
        },
    }
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    calls = []

    def fake_request(method, endpoint, **kwargs):
        calls.append((method, endpoint, kwargs))
        if endpoint == "/api/albums":
            return summaries
        album_id = endpoint.rsplit("/", 1)[-1]
        return details[album_id]

    monkeypatch.setattr(client, "_make_request", fake_request)
    result = client.build_asset_album_map()
    assert result.album_count == 2
    assert result.asset_albums == {
        "asset-a": ["Family", "Summer"],
        "asset-b": ["Summer"],
    }
    detail_calls = [call for call in calls if call[1] != "/api/albums"]
    assert len(detail_calls) == 2
    assert all(call[2]["params"] == {"withoutAssets": "false"} for call in detail_calls)


def test_album_detail_count_mismatch_fails_closed(monkeypatch):
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    summary = {"id": "album-one", "albumName": "Summer", "assetCount": 2, "assets": []}
    detail = {**summary, "assets": []}
    monkeypatch.setattr(client, "get_all_albums", lambda: [summary])
    monkeypatch.setattr(client, "get_album_by_id", lambda _album_id: detail)
    with pytest.raises(ImmichApiError, match="assetCount=2"):
        client.build_asset_album_map()


def test_album_detail_identity_mismatch_fails_closed(monkeypatch):
    client = ImmichApiClient("http://example.test", "key", max_retries=0)
    summary = {"id": "album-one", "albumName": "Summer", "assetCount": 0, "assets": []}
    detail = {**summary, "id": "wrong-album"}
    monkeypatch.setattr(client, "get_all_albums", lambda: [summary])
    monkeypatch.setattr(client, "get_album_by_id", lambda _album_id: detail)
    with pytest.raises(ImmichApiError, match="id mismatch"):
        client.build_asset_album_map()
