import redis
from common.config import config

class RedisClient:
    def __init__(self):
        self.redis_pool = redis.ConnectionPool(
            host=config.redis_host, 
            port=config.redis_port, 
            db=config.redis_db, 
            password=config.redis_password
        )
        self.redis_client = redis.Redis(connection_pool=self.redis_pool)
        self.redis_prefix = config.redis_prefix

    def get_key(self, key):
        return f"{self.redis_prefix}:{key}"

    def get(self, key):
        return self.redis_client.get(self.get_key(key))

    def set(self, key, value, ex=None):
        if ex is None:
            ex = config.redis_ttl
        return self.redis_client.set(self.get_key(key), value, ex=ex)
    
    def setex(self, key, time, value):
        return self.redis_client.setex(self.get_key(key), time, value)
    
    def exists(self, key):
        return self.redis_client.exists(self.get_key(key))
    
    def delete(self, key):
        return self.redis_client.delete(self.get_key(key))
    
    def expire(self, key, time):
        return self.redis_client.expire(self.get_key(key), time)

redis_client = RedisClient()