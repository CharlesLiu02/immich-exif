# Immich API client with pagination, retry logic, and album management
import requests
import time
import logging
from typing import Dict, List, Optional, Generator, Any


logger = logging.getLogger(__name__)


class ImmichApiClient:
    """Client for Immich API with pagination and retry support."""
    
    def __init__(self, api_url: str, api_key: str, max_retries: int = 3):
        self.api_url = api_url.rstrip('/')
        self.api_key = api_key
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({
            'X-API-Key': api_key,
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        })
    
    def _make_request(self, method: str, endpoint: str, **kwargs) -> Dict[str, Any]:
        """Make API request with retry logic and exponential backoff."""
        url = f"{self.api_url}{endpoint}"
        
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.request(method, url, **kwargs)
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                if attempt == self.max_retries:
                    logger.error(f"Failed to {method} {endpoint} after {self.max_retries + 1} attempts: {e}")
                    raise
                
                # Exponential backoff: 1s, 2s, 4s
                wait_time = 2 ** attempt
                logger.warning(f"Request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. Retrying in {wait_time}s...")
                time.sleep(wait_time)
        
        # This should never be reached, but just in case
        raise Exception(f"Failed to complete request after {self.max_retries + 1} attempts")
    
    def search_assets_updated_since(self, timestamp: str, page: Optional[int] = None) -> Dict[str, Any]:
        """Search for assets updated since a specific timestamp."""
        endpoint = '/api/search/metadata'
        payload = {
            'updatedAfter': timestamp
        }
        
        if page is not None:
            payload['page'] = page
        
        return self._make_request('POST', endpoint, json=payload)
    
    def get_all_assets_paginated(self, updated_after: Optional[str] = None) -> Generator[List[Dict], None, None]:
        """Get all assets with pagination support."""
        # Use 1800 date for initial sync to get all assets
        timestamp = updated_after or "1800-01-01T00:00:00.000Z"
        page = 1
        
        while True:
            try:
                response = self.search_assets_updated_since(timestamp, page)
                assets = response.get('assets', {}).get('items', [])
                
                if not assets:
                    logger.debug(f"No more assets found on page {page}")
                    break
                
                logger.debug(f"Retrieved {len(assets)} assets on page {page}")
                yield assets
                
                page += 1
                
                # Check if we've reached the end
                total_pages = response.get('assets', {}).get('total', 0)
                if page > total_pages:
                    break
                    
            except Exception as e:
                logger.error(f"Error fetching assets page {page}: {e}")
                break
    
    def get_asset_by_id(self, asset_id: str) -> Dict[str, Any]:
        """Get detailed asset information by ID."""
        endpoint = f'/api/assets/{asset_id}'
        return self._make_request('GET', endpoint)
    
    def get_all_albums(self) -> List[Dict[str, Any]]:
        """Get list of all albums."""
        endpoint = '/api/albums'
        
        try:
            response = self._make_request('GET', endpoint)
            albums = response if isinstance(response, list) else []
            logger.debug(f"Retrieved {len(albums)} albums")
            return albums
        except Exception as e:
            logger.error(f"Error fetching albums: {e}")
            return []
    
    def get_album_by_id(self, album_id: str) -> Dict[str, Any]:
        """Get album details including asset list by ID."""
        endpoint = f'/api/albums/{album_id}'
        return self._make_request('GET', endpoint)
    
    def build_asset_album_map(self) -> Dict[str, List[str]]:
        """Build mapping of asset_id to list of album names."""
        asset_album_map = {}
        
        try:
            albums = self.get_all_albums()
            
            for album in albums:
                album_name = album.get('albumName', '')
                album_id = album.get('id', '')
                
                if not album_name or not album_id:
                    logger.warning(f"Skipping album with missing name or ID: {album}")
                    continue
                
                # Get detailed album info with assets
                try:
                    album_details = self.get_album_by_id(album_id)
                    assets = album_details.get('assets', [])
                    
                    for asset in assets:
                        asset_id = asset.get('id')
                        if asset_id:
                            if asset_id not in asset_album_map:
                                asset_album_map[asset_id] = []
                            asset_album_map[asset_id].append(album_name)
                    
                    logger.debug(f"Processed album '{album_name}' with {len(assets)} assets")
                    
                except Exception as e:
                    logger.warning(f"Error processing album '{album_name}' ({album_id}): {e}")
                    continue
            
            logger.info(f"Built asset-album mapping for {len(asset_album_map)} assets across {len(albums)} albums")
            
        except Exception as e:
            logger.error(f"Error building asset-album mapping: {e}")
        
        return asset_album_map