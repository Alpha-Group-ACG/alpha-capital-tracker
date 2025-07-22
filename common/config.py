"""
Centralized configuration management using .env files
"""
import os
from pathlib import Path
from dotenv import load_dotenv
from typing import Optional

# Load environment variables from .env file
env_path = Path(__file__).parent.parent / '.env'
load_dotenv(dotenv_path=env_path)

class Config:
    """Centralized configuration class"""
    
    def __init__(self):
        # Environment
        self.environment = os.getenv('ENVIRONMENT', 'development')
        self.debug = os.getenv('DEBUG', 'False').lower() == 'true'
        
        # Database Configuration
        if self.environment == 'production':
            self.db_host = os.getenv('DB_PROXY_HOST')
        else:
            self.db_host = os.getenv('DB_HOST')
        
        self.db_port = int(os.getenv('DB_PORT'))
        self.db_user = os.getenv('DB_USER')
        self.db_password = os.getenv('DB_PASSWORD')
        self.db_name = os.getenv('DB_NAME')
        
        # API Keys
        self.mt5_api_key = os.getenv('MT5_API_KEY')
        self.ctrader_api_key = os.getenv('CTRADER_API_KEY')
        self.dxtrade_api_key = os.getenv('DXTRADE_API_KEY')
        self.tradelocker_api_key = os.getenv('TRADELOCKER_API_KEY')
        self.backend_api_key = os.getenv('BACKEND_API_KEY')
        
        # Redis Configuration
        self.redis_host = os.getenv('REDIS_HOST')
        self.redis_port = int(os.getenv('REDIS_PORT'))
        self.redis_db = int(os.getenv('REDIS_DB'))
        self.redis_prefix = os.getenv('REDIS_PREFIX')
        self.redis_password = os.getenv('REDIS_PASSWORD')
        
        # Application Settings
        self.app_name = os.getenv('APP_NAME')
        self.log_level = os.getenv('LOG_LEVEL', 'ERROR')
        
        # Performance Tuning Settings
        self.batch_size = int(os.getenv('BATCH_SIZE', '50'))
        self.max_concurrent_workers = int(os.getenv('MAX_CONCURRENT_WORKERS', '10'))
        self.processing_interval = int(os.getenv('PROCESSING_INTERVAL', '30'))
        self.cache_ttl = int(os.getenv('CACHE_TTL', '300'))
        self.redis_ttl = int(os.getenv('REDIS_TTL', '3600'))

        self.mongo_connection_string = os.getenv('MONGO_CONNECTION_STRING')
        self.mongo_creds_aws_secret_name = os.getenv('MONGO_CREDS_AWS_SECRET_NAME')
        self.mongo_creds_aws_region = os.getenv('MONGO_CREDS_AWS_REGION')
        self.mongo_creds_aws_access_key_id = os.getenv('MONGO_CREDS_AWS_ACCESS_KEY_ID')
        self.mongo_creds_aws_secret_access_key = os.getenv('MONGO_CREDS_AWS_SECRET_ACCESS_KEY')
        
    def get_database_connection_string(self) -> str:
        """Build database connection string"""
        if all([self.db_host, self.db_user, self.db_password, self.db_name]):
            return f"postgresql://{self.db_user}:{self.db_password}@{self.db_host}:{self.db_port}/{self.db_name}"
        else:
            raise ValueError("Database configuration is incomplete")
    
    def validate_config(self) -> list:
        """Validate configuration and return list of missing required variables"""
        missing = []
        
        # Add your required environment variables here
        required_vars = [
            'ENVIRONMENT', 
            'DB_HOST', 
            'DB_USER', 
            'DB_PASSWORD', 
            'DB_NAME', 
            'DB_PORT', 
            'DB_PROXY_HOST', 
            'MT5_API_KEY', 
            'CTRADER_API_KEY', 
            'DXTRADE_API_KEY', 
            'TRADELOCKER_API_KEY', 
            'REDIS_HOST', 
            'REDIS_PORT', 
            'REDIS_DB', 
            'REDIS_PREFIX', 
            'REDIS_PASSWORD', 
            'APP_NAME', 
            'LOG_LEVEL', 
            'BACKEND_API_KEY', 
            'MONGO_CONNECTION_STRING', 
            'MONGO_CREDS_AWS_SECRET_NAME', 
            'MONGO_CREDS_AWS_REGION', 
            'MONGO_CREDS_AWS_ACCESS_KEY_ID', 
            'MONGO_CREDS_AWS_SECRET_ACCESS_KEY'
        ]
        
        for var in required_vars:
            if not getattr(self, var.lower().replace('_', '_')):
                missing.append(var)
        
        return missing

# Global configuration instance
config = Config()