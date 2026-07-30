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

    def search_assets_updated_since(self, timestamp: str, page: int = 1) -> Dict[str, Any]:
        result = self._make_request("POST", "/api/search/metadata", json={
            "updatedAfter": timestamp,
            "page": page,
        })
        if not isinstance(result, dict):
            raise ImmichApiError("asset search response must be an object")
        return result

    def get_all_assets_paginated(self, updated_after: Optional[str] = None) -> Generator[List[Dict], None, None]:
        timestamp = updated_after or "1800-01-01T00:00:00.000Z"
        page = 1
        while True:
            response = self.search_assets_updated_since(timestamp, page)
            assets_obj = response.get("assets")
            if not isinstance(assets_obj, dict):
                raise ImmichApiError("asset search response missing assets object")
            items = assets_obj.get("items")
            if not isinstance(items, list):
                raise ImmichApiError("asset search response items must be a list")
            if items:
                yield items
            # Immich uses pages for `total`, but tolerate APIs exposing total pages.
            total_pages = assets_obj.get("totalPages", assets_obj.get("total", page))
            try:
                total_pages = int(total_pages)
            except (TypeError, ValueError) as exc:
                raise ImmichApiError("asset page total is invalid") from exc
            if page >= total_pages or not items:
                break
            page += 1

    def get_asset_by_id(self, asset_id: str) -> Dict[str, Any]:
        result = self._make_request("GET", f"/api/assets/{asset_id}")
        if not isinstance(result, dict):
            raise ImmichApiError(f"asset {asset_id} response must be an object")
        return result

    def get_all_albums(self) -> List[Dict[str, Any]]:
        response = self._make_request("GET", "/api/albums")
        if not isinstance(response, list):
            raise ImmichApiError("album response must be a list")
        if any(not isinstance(album, dict) for album in response):
            raise ImmichApiError("album response contains a non-object")
        return response

    def get_album_by_id(self, album_id: str) -> Dict[str, Any]:
        # Immich 2.7.5's list response intentionally contains assets: [], even
        # when assetCount is non-zero. The detail endpoint includes assets unless
        # `withoutAssets=true`; send false explicitly to guard against server or
        # proxy defaults changing.
        response = self._make_request(
            "GET", f"/api/albums/{album_id}", params={"withoutAssets": "false"}
        )
        if not isinstance(response, dict):
            raise ImmichApiError(f"album {album_id} response must be an object")
        return response

    @staticmethod
    def _album_assets(album: Dict[str, Any], album_id: str) -> List[Dict[str, Any]]:
        """Validate Immich 2.7 album detail assets and count consistency."""
        assets = album.get("assets")
        if not isinstance(assets, list):
            raise ImmichApiError(f"album {album_id} is missing a valid assets list")
        count = album.get("assetCount")
        if count is not None:
            try:
                expected_count = int(count)
            except (TypeError, ValueError) as exc:
                raise ImmichApiError(f"album {album_id} has invalid assetCount: {count!r}") from exc
            if expected_count != len(assets):
                raise ImmichApiError(
                    f"album {album_id} detail returned {len(assets)} assets but assetCount={expected_count}"
                )
        return assets

    def build_asset_album_map(self) -> AlbumMapResult:
        albums = self.get_all_albums()
        asset_album_map: Dict[str, List[str]] = {}
        for summary in albums:
            name, album_id = summary.get("albumName"), summary.get("id")
            if not isinstance(name, str) or not name or not isinstance(album_id, str) or not album_id:
                raise ImmichApiError(f"album is missing a valid name or id: {summary!r}")

            # Do not consume `summary.assets`: Immich 2.7.5 maps GET /albums with
            # `withAssets=false`, so that field is always [] while assetCount may
            # be positive. Always fetch GET /albums/{id} and verify its payload.
            details = self.get_album_by_id(album_id)
            detail_id = details.get("id")
            detail_name = details.get("albumName")
            if detail_id != album_id:
                raise ImmichApiError(
                    f"album detail id mismatch: requested {album_id!r}, got {detail_id!r}"
                )
            if detail_name != name:
                raise ImmichApiError(
                    f"album {album_id} name changed during scan: {name!r} -> {detail_name!r}"
                )
            assets = self._album_assets(details, album_id)
            for asset in assets:
                if not isinstance(asset, dict) or not asset.get("id"):
                    raise ImmichApiError(f"album {album_id} contains an invalid asset")
                asset_album_map.setdefault(str(asset["id"]), []).append(name)
        for names in asset_album_map.values():
            names.sort()
        logger.info("Built album map for %d assets across %d albums", len(asset_album_map), len(albums))
        return AlbumMapResult(asset_album_map, len(albums))
