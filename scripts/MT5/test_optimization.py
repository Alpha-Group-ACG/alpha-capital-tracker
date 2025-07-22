#!/usr/bin/env python3
"""
Test script to validate the optimized evaluation implementation
"""
import sys
import os
import time
import json
from unittest.mock import Mock, patch

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config import config
from common.database import db
from common.api_clients import mt5_client
from utils.logger import setup_logger

logger = setup_logger('test_optimization', 'logs/test_optimization.log', config.log_level)

def test_batch_processing():
    """Test batch processing functionality"""
    logger.info("Testing batch processing...")
    
    try:
        # Test with a small batch size
        import importlib.util
        spec = importlib.util.spec_from_file_location("evaluations", "scripts/MT5/1step/1_evaluations.py")
        evaluations = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluations)
        
        get_accounts_batch = evaluations.get_accounts_batch
        get_total_accounts_count = evaluations.get_total_accounts_count
        
        total_count = get_total_accounts_count()
        logger.info(f"Total accounts to process: {total_count}")
        
        # Test first batch
        batch = get_accounts_batch(batch_size=5, offset=0)
        logger.info(f"First batch size: {len(batch)}")
        
        if batch:
            logger.info(f"Sample account: {batch[0]}")
        
        return True
        
    except Exception as e:
        logger.error(f"Batch processing test failed: {e}")
        return False

def test_concurrent_processing():
    """Test concurrent processing functionality"""
    logger.info("Testing concurrent processing...")
    
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("evaluations", "scripts/MT5/1step/1_evaluations.py")
        evaluations = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluations)
        
        process_single_account = evaluations.process_single_account
        process_account_batch_concurrent = evaluations.process_account_batch_concurrent
        
        # Mock account data
        mock_accounts = [
            ("12345", json.dumps([{"balance": "10000", "equity": "10000", "time": "2024-01-01 00:00:00"}])),
            ("12346", json.dumps([{"balance": "10000", "equity": "10000", "time": "2024-01-01 00:00:00"}])),
        ]
        
        # Mock MT5 API response
        with patch.object(mt5_client, 'get_account_balance') as mock_get_balance:
            mock_get_balance.return_value = {"balance": "10050", "equity": "10050"}
            
            # Test single account processing
            result = process_single_account(mock_accounts[0])
            logger.info(f"Single account result: {result is not None}")
            
            # Test batch processing
            results = process_account_batch_concurrent(mock_accounts, max_workers=2)
            logger.info(f"Batch processing results: {len(results)}")
        
        return True
        
    except Exception as e:
        logger.error(f"Concurrent processing test failed: {e}")
        return False

def test_redis_functionality():
    """Test Redis caching functionality"""
    logger.info("Testing Redis functionality...")
    
    try:
        from common.redis_client import redis_client
        
        # Test basic operations
        test_key = "test_key"
        test_value = "test_value"
        
        # Set value
        redis_client.set(test_key, test_value, ex=60)
        logger.info("Redis set operation successful")
        
        # Get value
        retrieved_value = redis_client.get(test_key)
        logger.info(f"Redis get operation: {retrieved_value}")
        
        # Test exists
        exists = redis_client.exists(test_key)
        logger.info(f"Redis exists operation: {exists}")
        
        # Clean up
        redis_client.delete(test_key)
        logger.info("Redis delete operation successful")
        
        return True
        
    except Exception as e:
        logger.error(f"Redis test failed: {e}")
        return False

def test_configuration():
    """Test configuration loading"""
    logger.info("Testing configuration...")
    
    try:
        # Test performance settings
        logger.info(f"Batch size: {config.batch_size}")
        logger.info(f"Max workers: {config.max_concurrent_workers}")
        logger.info(f"Processing interval: {config.processing_interval}")
        logger.info(f"Cache TTL: {config.cache_ttl}")
        
        # Validate required settings
        missing_vars = config.validate_config()
        if missing_vars:
            logger.warning(f"Missing configuration variables: {missing_vars}")
        else:
            logger.info("All required configuration variables are set")
        
        return True
        
    except Exception as e:
        logger.error(f"Configuration test failed: {e}")
        return False

def test_database_connection():
    """Test database connection"""
    logger.info("Testing database connection...")
    
    try:
        # Test simple query
        result = db.fetch_one("SELECT 1 as test")
        logger.info(f"Database connection test: {result}")
        
        return True
        
    except Exception as e:
        logger.error(f"Database connection test failed: {e}")
        return False

def run_all_tests():
    """Run all tests"""
    logger.info("Starting optimization tests...")
    
    tests = [
        ("Configuration", test_configuration),
        ("Database Connection", test_database_connection),
        ("Redis Functionality", test_redis_functionality),
        ("Batch Processing", test_batch_processing),
        ("Concurrent Processing", test_concurrent_processing),
    ]
    
    results = {}
    
    for test_name, test_func in tests:
        logger.info(f"\n{'='*50}")
        logger.info(f"Running test: {test_name}")
        logger.info(f"{'='*50}")
        
        start_time = time.time()
        try:
            success = test_func()
            test_time = time.time() - start_time
            results[test_name] = {
                "success": success,
                "time": test_time
            }
            logger.info(f"Test {test_name}: {'PASSED' if success else 'FAILED'} ({test_time:.2f}s)")
        except Exception as e:
            test_time = time.time() - start_time
            results[test_name] = {
                "success": False,
                "time": test_time,
                "error": str(e)
            }
            logger.error(f"Test {test_name}: FAILED ({test_time:.2f}s) - {e}")
    
    # Summary
    logger.info(f"\n{'='*50}")
    logger.info("TEST SUMMARY")
    logger.info(f"{'='*50}")
    
    passed = 0
    total = len(tests)
    
    for test_name, result in results.items():
        status = "PASSED" if result["success"] else "FAILED"
        logger.info(f"{test_name}: {status} ({result['time']:.2f}s)")
        if result["success"]:
            passed += 1
    
    logger.info(f"\nOverall: {passed}/{total} tests passed")
    
    if passed == total:
        logger.info("All tests passed! The optimization is ready to use.")
    else:
        logger.warning("Some tests failed. Please check the configuration and dependencies.")
    
    return passed == total

if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1) 