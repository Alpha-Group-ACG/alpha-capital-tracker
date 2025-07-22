"""
Common database operations and connection management
"""
import psycopg2
from psycopg2.extras import RealDictCursor
from contextlib import contextmanager
import logging
from .config import Config
from pymongo import MongoClient
import boto3
from botocore.exceptions import ClientError
import json
import os
import base64
from utils.aws import get_secret

config = Config()

logger = logging.getLogger(__name__)

class DatabaseManager:
    """Database connection and operations manager"""
    
    def __init__(self):
        self.connection_string = config.get_database_connection_string()
    
    @contextmanager
    def get_connection(self):
        """Context manager for database connections"""
        conn = None
        try:
            conn = psycopg2.connect(
                self.connection_string,
                cursor_factory=RealDictCursor
            )
            yield conn
        except Exception as e:
            if conn:
                conn.rollback()
            logger.error(f"Database error: {e}")
            raise
        finally:
            if conn:
                conn.close()
    
    def execute_query(self, query: str, params=None, fetch=False):
        """Execute a query and optionally fetch results"""
        with self.get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(query, params)
                
                if fetch:
                    if cursor.description:
                        return cursor.fetchall()
                    return []
                
                conn.commit()
                return cursor.rowcount
    
    def fetch_one(self, query: str, params=None):
        """Fetch single result"""
        with self.get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(query, params)
                return cursor.fetchone()
    
    def fetch_all(self, query: str, params=None):
        """Fetch all results"""
        with self.get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(query, params)
                return cursor.fetchall()
    
    def insert_record(self, table: str, data: dict):
        """Insert a record into table"""
        columns = ', '.join(data.keys())
        placeholders = ', '.join(['%s'] * len(data))
        query = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        
        return self.execute_query(query, list(data.values()))
    
    def update_record(self, table: str, data: dict, where_clause: str, where_params=None):
        """Update records in table"""
        set_clause = ', '.join([f"{k} = %s" for k in data.keys()])
        query = f"UPDATE {table} SET {set_clause} WHERE {where_clause}"
        
        params = list(data.values())
        if where_params:
            params.extend(where_params)
        
        return self.execute_query(query, params)

class MongoManager:
    def __init__(self):
        secrets = json.loads(get_secret(config.mongo_creds_aws_secret_name, config.mongo_creds_aws_region, config.mongo_creds_aws_access_key_id, config.mongo_creds_aws_secret_access_key))
        mongo_connection_string = config.mongo_connection_string
        ca_b64 = secrets["CA_B64"]
        pk_b64 = secrets["MONGO_PK_B64"]
        ca_path = "ca.crt"
        pem_path = "mongo-ser.pem"

        if ca_b64 and not os.path.exists(ca_path):
            try:
                with open(ca_path, "wb") as f:
                    decoded = base64.b64decode(ca_b64)
                    f.write(decoded)
            except Exception as e:
                logger.error(f"Error writing CA cert: {e}")

        if pk_b64 and not os.path.exists(pem_path):
            try:
                with open(pem_path, "wb") as f:
                    decoded = base64.b64decode(pk_b64)
                    f.write(decoded)
            except Exception as e:
                logger.error(f"Error writing PEM cert: {e}")
        client = MongoClient(
            mongo_connection_string,
            tls=True,
            tlsCAFile=ca_path,
            tlsCertificateKeyFile=pem_path,
            serverSelectionTimeoutMS=30000,
            connectTimeoutMS=30000,
            socketTimeoutMS=30000,
            maxPoolSize=100
        )

        self.client = client
    

    def close(self):
        self.client.close()

    def get_collection(self, db_name, collection_name):
        db = self.client[db_name]
        return db[collection_name]
    

# Global database manager instance
db = DatabaseManager()
mongo_manager = MongoManager()