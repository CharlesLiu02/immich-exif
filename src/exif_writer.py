# EXIF writer using ExifTool for metadata operations
import os
import logging
import exiftool
from typing import Dict, Any, Optional, List


logger = logging.getLogger(__name__)


class ExifWriter:
    """Writes metadata to photo and video files using ExifTool."""
    
    # Supported file extensions
    PHOTO_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.tiff', '.tif', 
                       '.heic', '.heif', '.dng', '.cr2', '.nef', '.arw'}
    VIDEO_EXTENSIONS = {'.mp4', '.mov', '.avi', '.mkv', '.m4v', '.3gp', '.webm'}
    
    def __init__(self):
        """Initialize ExifTool wrapper."""
        # ExifTool will be started when needed
        pass
    
    def is_supported_file(self, file_path: str) -> bool:
        """Check if file type is supported for EXIF operations."""
        if not os.path.exists(file_path):
            return False
        
        ext = os.path.splitext(file_path.lower())[1]
        return ext in self.PHOTO_EXTENSIONS or ext in self.VIDEO_EXTENSIONS
    
    def is_video(self, file_path: str) -> bool:
        """Check if file is a video format."""
        ext = os.path.splitext(file_path.lower())[1]
        return ext in self.VIDEO_EXTENSIONS
    
    def write_metadata(self, file_path: str, metadata: Dict[str, Any], 
                      previous_metadata: Optional[Dict[str, Any]] = None) -> bool:
        """Write metadata to file using ExifTool with diff-based parameter building."""
        if not self.is_supported_file(file_path):
            logger.warning(f"Unsupported file type: {file_path}")
            return False
        
        if not os.path.exists(file_path):
            logger.error(f"File does not exist: {file_path}")
            return False
        
        is_video_file = self.is_video(file_path)
        
        # Build ExifTool parameters based on metadata differences
        params = self._build_exif_parameters(metadata, previous_metadata, is_video_file)
        
        if not params:
            logger.debug(f"No EXIF changes needed for {file_path}")
            return True
        
        try:
            with exiftool.ExifTool() as et:
                # Add overwrite flag and file path
                params.extend(['-overwrite_original', file_path])
                
                logger.info(f"Executing ExifTool with params: {params}")
                result = et.execute(*params)
                
                logger.info(f"ExifTool result: {result}")
                if result:
                    logger.info(f"Updated EXIF for {file_path}")
                else:
                    logger.warning(f"ExifTool returned empty result for {file_path}")
                
                return True
                
        except Exception as e:
            logger.error(f"Failed to update EXIF for {file_path}: {e}")
            return False
    
    def _build_exif_parameters(self, metadata: Dict[str, Any], 
                              previous_metadata: Optional[Dict[str, Any]], 
                              is_video: bool) -> List[str]:
        """Build ExifTool parameters based on metadata changes."""
        params = []
        previous = previous_metadata or {}
        
        # Handle albums (keywords) - need special handling for removals
        current_albums = metadata.get('albums', []) or []
        previous_albums = previous.get('albums', []) or []
        
        if current_albums != previous_albums:
            # Clear all existing keywords first, then add current ones
            params.append('-IPTC:Keywords=')
            
            # Add each album as separate keyword
            for album in current_albums:
                if album:  # Skip empty album names
                    params.append(f'-IPTC:Keywords={album}')
        
        # Handle favorite status
        current_favorite = metadata.get('is_favorite', False)
        previous_favorite = previous.get('is_favorite', False)
        
        if current_favorite != previous_favorite:
            if is_video:
                if current_favorite:
                    params.append('-QuickTime:Rating=5')
                else:
                    params.append('-QuickTime:Rating=')
            else:
                if current_favorite:
                    params.append('-XMP:Rating=5')
                else:
                    params.append('-XMP:Rating=')
        
        # Handle description
        current_desc = metadata.get('description', '')
        previous_desc = previous.get('description', '')
        
        if current_desc != previous_desc:
            if is_video:
                if current_desc:
                    params.append(f'-QuickTime:Description={current_desc}')
                else:
                    params.append('-QuickTime:Description=')
            else:
                if current_desc:
                    params.append(f'-EXIF:ImageDescription={current_desc}')
                    params.append(f'-XMP:Description={current_desc}')
                else:
                    params.append('-EXIF:ImageDescription=')
                    params.append('-XMP:Description=')
        
        # Handle location (GPS coordinates)
        current_lat = metadata.get('latitude')
        current_lon = metadata.get('longitude')
        previous_lat = previous.get('latitude')
        previous_lon = previous.get('longitude')
        
        if current_lat != previous_lat or current_lon != previous_lon:
            if current_lat is not None and current_lon is not None:
                # Set GPS coordinates
                params.append(f'-GPS:GPSLatitude={current_lat}')
                params.append(f'-GPS:GPSLongitude={current_lon}')
            else:
                # Clear GPS coordinates
                params.append('-GPS:GPSLatitude=')
                params.append('-GPS:GPSLongitude=')
        
        # Handle date/time
        current_datetime = metadata.get('date_time', '')
        previous_datetime = previous.get('date_time', '')
        
        if current_datetime != previous_datetime:
            if current_datetime:
                if is_video:
                    params.append(f'-QuickTime:CreateDate={current_datetime}')
                    params.append(f'-QuickTime:ModifyDate={current_datetime}')
                else:
                    params.append(f'-EXIF:DateTimeOriginal={current_datetime}')
                    params.append(f'-EXIF:CreateDate={current_datetime}')
            else:
                if is_video:
                    params.append('-QuickTime:CreateDate=')
                    params.append('-QuickTime:ModifyDate=')
                else:
                    params.append('-EXIF:DateTimeOriginal=')
                    params.append('-EXIF:CreateDate=')
        
        return params