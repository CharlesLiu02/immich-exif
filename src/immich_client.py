"""Immich API client with fail-closed pagination and album retrieval."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Generator, List, Optional

import requests

logger = logging.getLogger(__name__)


class ImmichApiError(RuntimeError):
    pass


@dataclass
class AlbumMapResult:
    asset_albums: Dict[str, List[str]]
    album_count: int


class ImmichApiClient:
    def __init__(self, api_url: str, api_key: str, max_retries: int = 3, timeout: float = 30):
        self.api_url = api_url.rstrip("/")
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "X-API-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    def _make_request(self, method: str, endpoint: str, **kwargs) -> Any:
        url = f"{self.api_url}{endpoint}"
        kwargs.setdefault("timeout", self.timeout)
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.request(method, url, **kwargs)
                response.raise_for_status()
                try:
                    return response.json()
                except ValueError as exc:
                    raise ImmichApiError(f"{method} {endpoint} returned invalid JSON") from exc
            except (requests.RequestException, ImmichApiError) as exc:
                if attempt == self.max_retries:
                    raise ImmichApiError(
                        f"{method} {endpoint} failed after {attempt + 1} attempts: {exc}"
                    ) from exc
                wait = 2 ** attempt
                logger.warning("Request attempt %d failed; retrying in %ds: %s", attempt + 1, wait, exc)
                time.sleep(wait)
        raise AssertionError("unreachable")

    # Immich 2.x defaulted an omitted search `visibility` to timeline; v3 defaults
    # to every non-locked visibility (including hidden Live Photo motion parts).
    # Send it explicitly so the scanned asset set is identical on v2 and v3.
    ASSET_SCAN_VISIBILITY = "timeline"
    ASSET_SCAN_PAGE_SIZE = 250
    # Album assetCount (v2 and v3) counts non-deleted timeline+archive members,
    # matching the v2 album-detail `assets` list this map used to consume.
    ALBUM_MEMBER_VISIBILITIES = ("timeline", "archive")
    ALBUM_MEMBER_PAGE_SIZE = 1000
    MAX_SEARCH_PAGES = 100_000

    def _search_metadata_pages(self, body: Dict[str, Any], label: str) -> Generator[List[Dict], None, None]:
        """Yield pages from POST /api/search/metadata, following `nextPage`.

        Immich 2.x/3.x report `total`/`count` as the size of the current page,
        not a page count, so pagination must follow `nextPage` (null on the
        final page). Any malformed or non-sequential cursor fails closed.
        """
        page = 1
        while True:
            response = self._make_request("POST", "/api/search/metadata", json={**body, "page": page})
            if not isinstance(response, dict):
                raise ImmichApiError(f"{label} search response must be an object")
            assets_obj = response.get("assets")
            if not isinstance(assets_obj, dict):
                raise ImmichApiError(f"{label} search response missing assets object")
            items = assets_obj.get("items")
            if not isinstance(items, list):
                raise ImmichApiError(f"{label} search response items must be a list")
            if any(not isinstance(item, dict) or not item.get("id") for item in items):
                raise ImmichApiError(f"{label} search returned an item without id")
            if items:
                yield items
            next_page = assets_obj.get("nextPage")
            if next_page is None:
                return
            if str(next_page) != str(page + 1):
                raise ImmichApiError(
                    f"{label} search returned unexpected nextPage {next_page!r} after page {page}"
                )
            if not items:
                raise ImmichApiError(f"{label} search returned an empty page with a nextPage cursor")
            page += 1
            if page > self.MAX_SEARCH_PAGES:
                raise ImmichApiError(f"{label} search exceeded {self.MAX_SEARCH_PAGES} pages")

    def get_all_assets_paginated(self, updated_after: Optional[str] = None) -> Generator[List[Dict], None, None]:
        timestamp = updated_after or "1800-01-01T00:00:00.000Z"
        yield from self._search_metadata_pages(
            {
                "updatedAfter": timestamp,
                "visibility": self.ASSET_SCAN_VISIBILITY,
                "size": self.ASSET_SCAN_PAGE_SIZE,
            },
            "asset",
        )

    def get_asset_by_id(self, asset_id: str) -> Dict[str, Any]:
        result = self._make_request("GET", f"/api/assets/{asset_id}")
        if not isinstance(result, dict):
            raise ImmichApiError(f"asset {asset_id} response must be an object")
        return result

    def get_all_albums(self) -> List[Dict[str, Any]]:
        # Owned albums only. v2 ignores the unknown query parameter and already
        # returns owned albums by default; v3 returns owned + shared-with-me
        # unless `isOwned=true` is sent.
        response = self._make_request("GET", "/api/albums", params={"isOwned": "true"})
        if not isinstance(response, list):
            raise ImmichApiError("album response must be a list")
        if any(not isinstance(album, dict) for album in response):
            raise ImmichApiError("album response contains a non-object")
        return response

    @staticmethod
    def _album_snapshot(albums: List[Dict[str, Any]]) -> Dict[str, tuple]:
        snapshot: Dict[str, tuple] = {}
        for summary in albums:
            name, album_id = summary.get("albumName"), summary.get("id")
            if not isinstance(name, str) or not name or not isinstance(album_id, str) or not album_id:
                raise ImmichApiError(f"album is missing a valid name or id: {summary!r}")
            count = summary.get("assetCount")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ImmichApiError(f"album {album_id} has invalid assetCount: {count!r}")
            if album_id in snapshot:
                raise ImmichApiError(f"album list contains duplicate id {album_id!r}")
            snapshot[album_id] = (name, count)
        return snapshot

    def get_album_asset_ids(self, album_id: str, expected_count: int) -> List[str]:
        """Return an album's member asset IDs via metadata search.

        Immich v3 removed `assets` from album responses. Search by `albumIds`
        works on v2 and v3; the result must match `assetCount` exactly.
        """
        asset_ids: List[str] = []
        for visibility in self.ALBUM_MEMBER_VISIBILITIES:
            body = {
                "albumIds": [album_id],
                "visibility": visibility,
                "size": self.ALBUM_MEMBER_PAGE_SIZE,
            }
            for items in self._search_metadata_pages(body, f"album {album_id}"):
                asset_ids.extend(str(item["id"]) for item in items)
        if len(set(asset_ids)) != len(asset_ids):
            raise ImmichApiError(f"album {album_id} member search returned duplicate assets")
        if len(asset_ids) != expected_count:
            raise ImmichApiError(
                f"album {album_id} member search returned {len(asset_ids)} assets "
                f"but assetCount={expected_count}"
            )
        return asset_ids

    def build_asset_album_map(self) -> AlbumMapResult:
        albums = self.get_all_albums()
        before = self._album_snapshot(albums)
        asset_album_map: Dict[str, List[str]] = {}
        for album_id, (name, count) in before.items():
            for asset_id in self.get_album_asset_ids(album_id, count):
                asset_album_map.setdefault(asset_id, []).append(name)
        # Membership is read with several requests; refuse a map built while
        # albums were renamed, added, removed, or changed size.
        after = self._album_snapshot(self.get_all_albums())
        if after != before:
            raise ImmichApiError("album list changed during album-map scan; retry next cycle")
        for names in asset_album_map.values():
            names.sort()
        logger.info("Built album map for %d assets across %d albums", len(asset_album_map), len(albums))
        return AlbumMapResult(asset_album_map, len(albums))
