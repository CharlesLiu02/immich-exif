# State management for tracking sync state and metadata diffs
import json
import os
import tempfile
import logging
from typing import Dict, Any, Optional


logger = logging.getLogger(__name__)


class StateManager:
    """Manages sync state and tracks metadata changes."""
    
    def __init__(self, state_file_path: str = "/app/state/sync_state.json"):
        self.state_file_path = state_file_path
        self._state = {
            "last_sync_time": None,
            "asset_metadata": {},
            "stats": {
                "total_synced": 0,
                "last_sync_duration": 0.0,
                "errors": 0
            }
        }
        self.load()
    
    def load(self) -> None:
        """Load state from JSON file."""
        if not os.path.exists(self.state_file_path):
            logger.info(f"State file does not exist, starting with empty state: {self.state_file_path}")
            return
        
        try:
            with open(self.state_file_path, 'r') as f:
                loaded_state = json.load(f)
                
                # Validate and merge loaded state
                if isinstance(loaded_state, dict):
                    self._state.update(loaded_state)
                    # Ensure stats section exists
                    if "stats" not in self._state:
                        self._state["stats"] = {
                            "total_synced": 0,
                            "last_sync_duration": 0.0,
                            "errors": 0
                        }
                    logger.info(f"Loaded state with {len(self._state['asset_metadata'])} assets")
                else:
                    logger.warning("Invalid state file format, starting fresh")
                    
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Corrupted state file {self.state_file_path}: {e}. Starting with empty state.")
    
    def save(self) -> None:
        """Save state to JSON file with atomic write."""
        os.makedirs(os.path.dirname(self.state_file_path), exist_ok=True)
        
        # Use atomic write - write to temp file then rename
        temp_fd, temp_path = tempfile.mkstemp(
            dir=os.path.dirname(self.state_file_path),
            suffix='.tmp'
        )
        
        try:
            with os.fdopen(temp_fd, 'w') as f:
                json.dump(self._state, f, indent=2, default=str)
            
            # Atomic rename
            os.rename(temp_path, self.state_file_path)
            logger.debug(f"State saved to {self.state_file_path}")
            
        except Exception as e:
            # Clean up temp file if something went wrong
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise e
    
    def get_last_sync_time(self) -> Optional[str]:
        """Get the timestamp of the last successful sync."""
        return self._state.get("last_sync_time")
    
    def set_last_sync_time(self, timestamp: str) -> None:
        """Set the timestamp of the last successful sync."""
        self._state["last_sync_time"] = timestamp
    
    def get_asset_metadata(self, asset_id: str) -> Optional[Dict[str, Any]]:
        """Get stored metadata for an asset."""
        return self._state["asset_metadata"].get(asset_id)
    
    def set_asset_metadata(self, asset_id: str, metadata: Dict[str, Any]) -> None:
        """Store metadata for an asset."""
        self._state["asset_metadata"][asset_id] = metadata.copy()
    
    def remove_asset_metadata(self, asset_id: str) -> None:
        """Remove stored metadata for an asset."""
        if asset_id in self._state["asset_metadata"]:
            del self._state["asset_metadata"][asset_id]
    
    def has_metadata_changed(self, asset_id: str, new_metadata: Dict[str, Any]) -> bool:
        """Check if asset metadata has changed compared to stored state."""
        previous_metadata = self.get_asset_metadata(asset_id)
        
        if previous_metadata is None:
            # First time seeing this asset
            return True
        
        # Compare all fields
        fields_to_compare = [
            'albums', 'is_favorite', 'description', 
            'latitude', 'longitude', 'date_time', 'original_path'
        ]
        
        for field in fields_to_compare:
            old_value = previous_metadata.get(field)
            new_value = new_metadata.get(field)
            
            # Handle None vs empty list for albums
            if field == 'albums':
                old_value = old_value or []
                new_value = new_value or []
                
                # Compare sorted lists to handle order differences
                if sorted(old_value) != sorted(new_value):
                    logger.debug(f"Asset {asset_id}: albums changed from {old_value} to {new_value}")
                    return True
            else:
                # For other fields, compare directly
                if old_value != new_value:
                    logger.debug(f"Asset {asset_id}: {field} changed from {old_value} to {new_value}")
                    return True
        
        return False
    
    def update_stats(self, total_synced_delta: int = 0, duration: float = 0.0, errors_delta: int = 0) -> None:
        """Update sync statistics."""
        stats = self._state["stats"]
        stats["total_synced"] += total_synced_delta
        stats["last_sync_duration"] = duration
        stats["errors"] += errors_delta
    
    def get_stats(self) -> Dict[str, Any]:
        """Get current sync statistics."""
        return self._state["stats"].copy()