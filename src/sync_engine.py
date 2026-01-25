# Sync engine orchestrating the metadata synchronization process
import os
import logging
from datetime import datetime
from typing import Tuple, Dict, Any, Optional
from .immich_client import ImmichApiClient
from .exif_writer import ExifWriter
from .state_manager import StateManager


logger = logging.getLogger(__name__)


class SyncEngine:
    """Orchestrates the sync process between Immich and file EXIF metadata."""
    
    def __init__(self, client: ImmichApiClient, exif_writer: ExifWriter, 
                 state_manager: StateManager, media_path: str):
        self.client = client
        self.exif_writer = exif_writer
        self.state_manager = state_manager
        self.media_path = media_path.rstrip('/')
    
    def run_sync(self) -> Tuple[int, int]:
        """Run a complete sync cycle. Returns (processed_count, error_count)."""
        logger.info("Starting sync cycle")
        
        # Get last sync time, use 1800 for initial sync
        last_sync_time = self.state_manager.get_last_sync_time()
        if last_sync_time is None:
            last_sync_time = "1800-01-01T00:00:00.000Z"
            logger.info("First sync - fetching all assets")
        else:
            logger.info(f"Incremental sync since {last_sync_time}")
        
        processed_count = 0
        error_count = 0
        batch_count = 0
        
        try:
            # Build asset-to-album mapping once per sync
            logger.info("Building asset-album mapping")
            asset_album_map = self.client.build_asset_album_map()
            
            # Collect all assets that need processing
            assets_to_process = set()
            
            # Add assets that were recently updated
            for asset_batch in self.client.get_all_assets_paginated(last_sync_time):
                for asset in asset_batch:
                    assets_to_process.add(asset.get('id'))
            
            # Add assets whose album membership may have changed
            for asset_id in asset_album_map.keys():
                current_albums = asset_album_map.get(asset_id, [])
                previous_metadata = self.state_manager.get_asset_metadata(asset_id)
                
                if previous_metadata:
                    previous_albums = previous_metadata.get('albums', []) or []
                    if sorted(current_albums) != sorted(previous_albums):
                        logger.debug(f"Asset {asset_id} album membership changed: {previous_albums} -> {current_albums}")
                        assets_to_process.add(asset_id)
                else:
                    # New asset (no previous metadata)
                    assets_to_process.add(asset_id)
            
            logger.info(f"Found {len(assets_to_process)} assets to process")
            
            # Process each asset individually
            for i, asset_id in enumerate(assets_to_process):
                try:
                    # Get full asset details
                    asset_details = self.client.get_asset_by_id(asset_id)
                    result = self._process_asset(asset_details, asset_album_map)
                    if result:
                        processed_count += 1
                    else:
                        error_count += 1
                        
                    # Log progress every 100 assets
                    if (i + 1) % 100 == 0:
                        logger.info(f"Processed {i + 1}/{len(assets_to_process)} assets...")
                        
                except Exception as e:
                    logger.error(f"Error processing asset {asset_id}: {e}")
                    error_count += 1
                
                # Save state periodically
                if processed_count > 0 and processed_count % 50 == 0:
                    self.state_manager.save()
            
            # Update sync timestamp to current UTC time
            current_time = datetime.utcnow().isoformat() + "Z"
            self.state_manager.set_last_sync_time(current_time)
            self.state_manager.save()
            
            logger.info(f"Sync complete: {processed_count} assets processed, {error_count} errors")
            
        except Exception as e:
            logger.error(f"Sync failed with error: {e}")
            error_count += 1
        
        return processed_count, error_count
    
    def _process_asset(self, asset: Dict[str, Any], asset_album_map: Dict[str, list]) -> bool:
        """Process a single asset. Returns True if successfully processed."""
        asset_id = asset.get('id')
        if not asset_id:
            logger.warning("Asset missing ID, skipping")
            return False
        
        try:
            # Get detailed asset information
            detailed_asset = self.client.get_asset_by_id(asset_id)
            
            # Map Immich data to metadata dict
            metadata = self._map_asset_to_metadata(detailed_asset, asset_album_map)
            
            # Check if metadata has changed
            if not self.state_manager.has_metadata_changed(asset_id, metadata):
                logger.debug(f"No changes for asset {asset_id}, skipping")
                return False
            
            # Get file path and validate it exists
            file_path = self._get_file_path(metadata.get('original_path', ''))
            if not file_path or not os.path.exists(file_path):
                logger.warning(f"File not found: {metadata.get('original_path', '')}")
                return False
            
            # Get previous metadata for diff comparison
            previous_metadata = self.state_manager.get_asset_metadata(asset_id)
            
            # Write EXIF metadata
            success = self.exif_writer.write_metadata(file_path, metadata, previous_metadata)
            
            if success:
                # Update state with new metadata
                self.state_manager.set_asset_metadata(asset_id, metadata)
                logger.debug(f"Successfully updated {file_path}")
                return True
            else:
                logger.error(f"Failed to write EXIF for {file_path}")
                return False
                
        except Exception as e:
            logger.error(f"Error processing asset {asset_id}: {e}")
            return False
    
    def _map_asset_to_metadata(self, asset: Dict[str, Any], 
                              asset_album_map: Dict[str, list]) -> Dict[str, Any]:
        """Map Immich asset data to metadata dictionary."""
        asset_id = asset.get('id', '')
        exif_info = asset.get('exifInfo', {}) or {}
        
        # Get albums for this asset
        albums = asset_album_map.get(asset_id, [])
        
        # Extract metadata fields
        metadata = {
            'albums': albums,
            'is_favorite': asset.get('isFavorite', False),
            'description': exif_info.get('description', '') or '',
            'latitude': exif_info.get('latitude'),
            'longitude': exif_info.get('longitude'),
            'date_time': exif_info.get('dateTimeOriginal', '') or '',
            'original_path': asset.get('originalPath', '') or ''
        }
        
        # Clean up None values for coordinates
        if metadata['latitude'] is None:
            metadata['latitude'] = None
        if metadata['longitude'] is None:
            metadata['longitude'] = None
        
        return metadata
    
    def _get_file_path(self, original_path: str) -> Optional[str]:
        """Convert Immich original path to actual file system path."""
        if not original_path:
            return None
        
        # If the original path is already absolute and within media_path, use it
        if original_path.startswith(self.media_path):
            return original_path
        
        # If it's a relative path, join with media_path
        if not original_path.startswith('/'):
            return os.path.join(self.media_path, original_path)
        
        # If it's an absolute path but not in media_path, try to make it relative
        # This handles cases where Immich's originalPath might have different mount points
        if original_path.startswith('/'):
            # Strip leading slash and join with media_path
            relative_path = original_path.lstrip('/')
            return os.path.join(self.media_path, relative_path)
        
        return original_path