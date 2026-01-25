# Main loop for continuous sync operation
import logging
import time
import traceback
from datetime import datetime, timedelta
from .config import Config
from .immich_client import ImmichApiClient
from .exif_writer import ExifWriter
from .state_manager import StateManager
from .sync_engine import SyncEngine


def setup_logging(config: Config):
    """Setup logging to both file and console."""
    # Create logs directory if it doesn't exist
    import os
    os.makedirs(os.path.dirname(config.log_file), exist_ok=True)
    
    # Configure logging format
    log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    
    # Setup file logging
    file_handler = logging.FileHandler(config.log_file)
    file_handler.setLevel(getattr(logging, config.log_level.upper()))
    file_handler.setFormatter(logging.Formatter(log_format))
    
    # Setup console logging
    console_handler = logging.StreamHandler()
    console_handler.setLevel(getattr(logging, config.log_level.upper()))
    console_handler.setFormatter(logging.Formatter(log_format))
    
    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, config.log_level.upper()))
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    
    return logging.getLogger(__name__)


def main():
    """Main entry point for the Immich EXIF Writer service."""
    logger = None
    
    try:
        # Load configuration
        config = Config()
        
        # Setup logging
        logger = setup_logging(config)
        
        # Log startup information
        logger.info("="*60)
        logger.info("Immich EXIF Writer - Starting up")
        logger.info("="*60)
        logger.info(f"Config file path: {config.config_path}")
        logger.info(f"Immich URL: {config.immich_url}")
        logger.info(f"Media path: {config.media_path}")
        logger.info(f"Sync interval: {config.sync_interval} seconds ({config.sync_interval/60:.1f} minutes)")
        logger.info(f"Log level: {config.log_level}")
        
        # Debug environment variables
        import os
        if 'IMMICH_URL' in os.environ:
            logger.info(f"IMMICH_URL env var: {os.environ['IMMICH_URL']}")
        if 'IMMICH_API_KEY' in os.environ:
            logger.info("IMMICH_API_KEY env var: [REDACTED]")
        
        # Initialize components
        logger.info("Initializing components...")
        
        client = ImmichApiClient(config.immich_url, config.immich_api_key)
        exif_writer = ExifWriter()
        state_manager = StateManager()
        sync_engine = SyncEngine(client, exif_writer, state_manager, config.media_path)
        
        logger.info("Components initialized successfully")
        
        # Main sync loop
        sync_count = 0
        while True:
            sync_count += 1
            
            # Log sync start
            logger.info("-" * 50)
            logger.info(f"Starting sync run #{sync_count}")
            start_time = time.time()
            
            try:
                # Run sync
                processed_count, error_count = sync_engine.run_sync()
                
                # Calculate duration
                duration = time.time() - start_time
                
                # Update stats
                state_manager.update_stats(
                    total_synced_delta=processed_count,
                    duration=duration,
                    errors_delta=error_count
                )
                
                # Save final state
                state_manager.save()
                
                # Log results
                stats = state_manager.get_stats()
                logger.info(f"Sync complete: {processed_count} assets processed, "
                           f"{error_count} errors, {duration:.1f} seconds")
                logger.info(f"Total stats: {stats['total_synced']} total synced, "
                           f"{stats['errors']} total errors")
                
            except Exception as e:
                logger.error(f"Sync failed with exception: {e}")
                logger.error(f"Traceback: {traceback.format_exc()}")
                # Continue loop even after error
            
            # Calculate next sync time
            next_sync_time = datetime.now() + timedelta(seconds=config.sync_interval)
            logger.info(f"Next sync in {config.sync_interval} seconds at {next_sync_time.strftime('%Y-%m-%d %H:%M:%S')}")
            
            # Sleep until next sync
            time.sleep(config.sync_interval)
    
    except KeyboardInterrupt:
        if logger:
            logger.info("Received interrupt signal, shutting down...")
        print("\nShutdown requested by user")
    
    except Exception as e:
        if logger:
            logger.error(f"Fatal error: {e}")
            logger.error(f"Traceback: {traceback.format_exc()}")
        else:
            print(f"Fatal error during startup: {e}")
            traceback.print_exc()
    
    finally:
        if logger:
            logger.info("Immich EXIF Writer shutdown complete")


if __name__ == "__main__":
    main()