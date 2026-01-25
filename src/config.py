# Configuration loader with YAML support and environment variable overrides
import os
import yaml
from typing import Dict, Any, Optional


class Config:
    """Loads and validates configuration from YAML file with environment variable overrides."""
    
    def __init__(self, config_path: str = "/app/config/config.yaml"):
        self.config_path = config_path
        self._config = self._load_config()
        self._validate_config()
    
    def _load_config(self) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        print(f"[DEBUG] Attempting to load config from: {self.config_path}")
        try:
            with open(self.config_path, 'r') as f:
                config = yaml.safe_load(f) or {}
                print(f"[DEBUG] Successfully loaded config: {config}")
        except FileNotFoundError:
            print(f"[DEBUG] Config file not found: {self.config_path}")
            raise FileNotFoundError(f"Configuration file not found: {self.config_path}")
        except yaml.YAMLError as e:
            print(f"[DEBUG] YAML error: {e}")
            raise ValueError(f"Invalid YAML in configuration file: {e}")
        
        # Apply environment variable overrides
        print(f"[DEBUG] Config before env overrides: {config}")
        self._apply_env_overrides(config)
        print(f"[DEBUG] Config after env overrides: {config}")
        
        return config
    
    def _apply_env_overrides(self, config: Dict[str, Any]) -> None:
        """Apply environment variable overrides to configuration."""
        # Immich API key override
        if 'IMMICH_API_KEY' in os.environ:
            if 'immich' not in config:
                config['immich'] = {}
            config['immich']['api_key'] = os.environ['IMMICH_API_KEY']
        
        # Immich URL override
        if 'IMMICH_URL' in os.environ:
            if 'immich' not in config:
                config['immich'] = {}
            config['immich']['url'] = os.environ['IMMICH_URL']
        
        # Media path override
        if 'MEDIA_PATH' in os.environ:
            if 'paths' not in config:
                config['paths'] = {}
            config['paths']['media_path'] = os.environ['MEDIA_PATH']
        
        # Sync interval override
        if 'SYNC_INTERVAL' in os.environ:
            if 'sync' not in config:
                config['sync'] = {}
            config['sync']['interval'] = int(os.environ['SYNC_INTERVAL'])
        
        # Log level override
        if 'LOG_LEVEL' in os.environ:
            if 'logging' not in config:
                config['logging'] = {}
            config['logging']['level'] = os.environ['LOG_LEVEL']
    
    def _validate_config(self) -> None:
        """Validate required configuration fields."""
        required_fields = [
            ('immich', 'url'),
            ('immich', 'api_key'),
            ('paths', 'media_path')
        ]
        
        for section, field in required_fields:
            if section not in self._config:
                raise ValueError(f"Missing required configuration section: {section}")
            if field not in self._config[section]:
                raise ValueError(f"Missing required configuration field: {section}.{field}")
            if not self._config[section][field]:
                raise ValueError(f"Configuration field cannot be empty: {section}.{field}")
        
        # Validate API key is not placeholder
        api_key = self._config['immich']['api_key']
        if api_key.startswith('YOUR_') and api_key.endswith('_HERE'):
            raise ValueError("API key must be set to a valid value, not placeholder")
    
    @property
    def immich_url(self) -> str:
        """Get Immich API URL."""
        return self._config['immich']['url'].rstrip('/')
    
    @property
    def immich_api_key(self) -> str:
        """Get Immich API key."""
        return self._config['immich']['api_key']
    
    @property
    def media_path(self) -> str:
        """Get media path where Immich files are mounted."""
        return self._config['paths']['media_path']
    
    @property
    def sync_interval(self) -> int:
        """Get sync interval in seconds."""
        return self._config.get('sync', {}).get('interval', 900)
    
    @property
    def log_level(self) -> str:
        """Get logging level."""
        return self._config.get('logging', {}).get('level', 'INFO')
    
    @property
    def log_file(self) -> str:
        """Get log file path."""
        return self._config.get('logging', {}).get('file', '/app/logs/exif-writer.log')