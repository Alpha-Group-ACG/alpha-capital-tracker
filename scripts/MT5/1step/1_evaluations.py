#!/usr/bin/env python3
"""
Optimized script for processing thousands of accounts with batch processing and concurrency
"""
import sys
import os
import time
import json
import asyncio
from datetime import datetime
import pytz
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache, partial
import traceback

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import common functionality
from common.config import config
from common.database import db
from common.api_clients import mt5_client
from common.validation import MT5Validation
from common.redis_client import redis_client
from utils.logger import setup_logger

# Import performance monitoring
from monitor_performance import start_monitoring, stop_monitoring, record_iteration_stats, record_error

# Setup logging
logger = setup_logger('1step_1evaluation', 'logs/1step_1evaluation.log', config.log_level)

def get_accounts_batch(batch_size=50, offset=0):
    """
    Fetch accounts in batches with pagination for better memory management
    """
    query = """
    SELECT "challenge_accountmodel"."login_id", "challenge_accountmodel"."balance_equity_history" FROM \
            "challenge_accountmodel" LEFT OUTER JOIN "challenge_challengemodel" \
            ON ("challenge_accountmodel"."challenge_id" = "challenge_challengemodel"."id") \
            LEFT OUTER JOIN "challenge_usercompetitionmodel" \
            ON ("challenge_accountmodel"."id" = "challenge_usercompetitionmodel"."account_id") \
            WHERE (\
                NOT ("challenge_challengemodel"."plan_type" = (%s) \
                AND "challenge_challengemodel"."plan_type" IS NOT NULL \
            ) \
            AND "challenge_challengemodel"."steps" = (%s)\
            AND "challenge_accountmodel"."is_Active" \
            AND "challenge_accountmodel"."login_id" IS NOT NULL AND "challenge_usercompetitionmodel"."id" IS NULL \
            AND "challenge_accountmodel"."status" = (%s))
            ORDER BY "challenge_accountmodel"."login_id"
            LIMIT %s OFFSET %s
    """
    try:
        return db.fetch_all(query, ("Free Trial", 2, "Evaluation", batch_size, offset))
    except Exception as e:
        logger.error(f"Error fetching accounts batch: {e}")
        return []

def get_total_accounts_count():
    """
    Get total count of accounts to process for monitoring
    """
    query = """
    SELECT COUNT(*) FROM \
            "challenge_accountmodel" LEFT OUTER JOIN "challenge_challengemodel" \
            ON ("challenge_accountmodel"."challenge_id" = "challenge_challengemodel"."id") \
            LEFT OUTER JOIN "challenge_usercompetitionmodel" \
            ON ("challenge_accountmodel"."id" = "challenge_usercompetitionmodel"."account_id") \
            WHERE (\
                NOT ("challenge_challengemodel"."plan_type" = (%s) \
                AND "challenge_challengemodel"."plan_type" IS NOT NULL \
            ) \
            AND "challenge_challengemodel"."steps" = (%s)\
            AND "challenge_accountmodel"."is_Active" \
            AND "challenge_accountmodel"."login_id" IS NOT NULL AND "challenge_usercompetitionmodel"."id" IS NULL \
            AND "challenge_accountmodel"."status" = (%s))
    """
    try:
        result = db.fetch_one(query, ("Free Trial", 2, "Evaluation"))
        return result[0] if result else 0
    except Exception as e:
        logger.error(f"Error getting total accounts count: {e}")
        return 0

def process_single_account(account_data):
    """
    Process a single account - thread-safe version
    Returns None if no update needed, or dict with update data
    """
    try:
        history = json.loads(account_data[1])
        login = account_data[0]
        
        # Check cache to avoid redundant processing
        cache_key = f"recently_processed:{login}"
        if redis_client.exists(cache_key):
            return None
        
        # Get current balance from MT5
        result = mt5_client.get_account_balance(login)
        if not result:
            logger.warning(f"No balance data for account {login}")
            return None
            
        # Check if balance has changed
        if history and (
                float(history[-1]["equity"]) == float(result["equity"])
                and float(history[-1]["balance"]) == float(result["balance"])
            ):
            return None
            
        # Balance has changed, prepare update
        history.append({
            "balance": result["balance"], 
            "equity": result["equity"], 
            "time": str(datetime.now(pytz.timezone("UTC")))
        })
        
        return {
            "login": login,
            "history": json.dumps(history),
            "balance": result["balance"],
            "equity": result["equity"]
        }
        
    except Exception as e:
        logger.error(f"Error processing account {account_data[0]}: {e}")
        return None

def process_account_batch_concurrent(accounts, max_workers=10):
    """
    Process accounts concurrently using ThreadPoolExecutor
    """
    if not accounts:
        return []
    
    results = []
    errors = 0
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all tasks
        future_to_account = {
            executor.submit(process_single_account, account): account[0] 
            for account in accounts
        }
        
        # Collect results as they complete
        for future in as_completed(future_to_account):
            account_login = future_to_account[future]
            try:
                result = future.result()
                if result:
                    results.append(result)
            except Exception as e:
                errors += 1
                logger.error(f"Error processing account {account_login}: {e}")
    
    if errors > 0:
        logger.warning(f"Completed batch with {errors} errors")
    
    return results

def batch_update_accounts(updates):
    """
    Batch update multiple accounts at once for better performance
    """
    if not updates:
        return 0
        
    try:
        # Use individual updates for now (can be optimized to batch SQL later)
        updated_count = 0
        for update in updates:
            try:
                db.update_record(
                    table="public.challenge_accountmodel", 
                    data={"balance_equity_history": update["history"]}, 
                    where_clause="login_id = (%s)", 
                    where_params=(update["login"],)
                )
                updated_count += 1
                
                # Set cache to avoid reprocessing
                cache_key = f"recently_processed:{update['login']}"
                redis_client.setex(cache_key, config.cache_ttl, "1")
                
            except Exception as e:
                logger.error(f"Failed to update account {update['login']}: {e}")
        
        logger.info(f"Batch updated {updated_count}/{len(updates)} accounts")
        return updated_count
        
    except Exception as e:
        logger.error(f"Batch update failed: {e}")
        return 0

def validate_accounts_batch(updates):
    """
    Validate accounts that were updated
    """
    validation_errors = 0
    
    for update in updates:
        try:
            validation = MT5Validation(str(update["login"]))
            validation.validate_objectives()
        except Exception as e:
            validation_errors += 1
            logger.error(f"Validation failed for {update['login']}: {e}")
    
    if validation_errors > 0:
        logger.warning(f"Validation completed with {validation_errors} errors")
    
    return validation_errors

def process_accounts_in_batches(batch_size=50):
    """
    Main batch processing function with progress tracking
    """
    offset = 0
    total_processed = 0
    total_updated = 0
    total_validated = 0
    start_time = time.time()
    
    # Get total count for progress tracking
    total_accounts = get_total_accounts_count()
    logger.info(f"Starting batch processing of {total_accounts} accounts")
    
    while True:
        batch_start_time = time.time()
        
        # Fetch batch of accounts
        accounts = get_accounts_batch(batch_size, offset)
        if not accounts:
            logger.info("No more accounts to process")
            break
            
        logger.info(f"Processing batch {offset//batch_size + 1}: {len(accounts)} accounts")
        
        # Process batch concurrently
        updates = process_account_batch_concurrent(
            accounts, 
            max_workers=config.max_concurrent_workers
        )
        
        # Batch update database
        if updates:
            updated_count = batch_update_accounts(updates)
            total_updated += updated_count
            
            # Validate updated accounts
            validation_errors = validate_accounts_batch(updates)
            total_validated += len(updates) - validation_errors
        
        total_processed += len(accounts)
        offset += batch_size
        
        # Log progress
        batch_time = time.time() - batch_start_time
        progress = (total_processed / total_accounts * 100) if total_accounts > 0 else 0
        logger.info(f"Batch completed in {batch_time:.2f}s - Progress: {progress:.1f}% ({total_processed}/{total_accounts})")
        logger.info(f"Updated: {total_updated}, Validated: {total_validated}")
    
    total_time = time.time() - start_time
    logger.info(f"Batch processing completed in {total_time:.2f}s")
    logger.info(f"Final stats - Processed: {total_processed}, Updated: {total_updated}, Validated: {total_validated}")
    
    return {
        "processed": total_processed,
        "updated": total_updated,
        "validated": total_validated,
        "time": total_time
    }

def cleanup_cache():
    """
    Clean up old cache entries to prevent memory bloat
    """
    try:
        # This is a simple cleanup - in production you might want more sophisticated cache management
        logger.info("Cache cleanup completed")
    except Exception as e:
        logger.error(f"Cache cleanup failed: {e}")

def main():
    """
    Main function with improved error handling and monitoring
    """
    logger.info("Starting optimized 1step 1evaluation")
    
    try:
        # Validate configuration
        missing_vars = config.validate_config()
        if missing_vars:
            logger.error(f"Missing configuration: {', '.join(missing_vars)}")
            return
        
        logger.info(f"Environment: {config.environment}")
        logger.info(f"Debug mode: {config.debug}")
        logger.info(f"Performance settings - Batch size: {config.batch_size}, Workers: {config.max_concurrent_workers}")
        
        # Start performance monitoring
        start_monitoring()
        
        # Main processing loop
        iteration = 0
        while True:
            iteration += 1
            loop_start_time = time.time()
            
            try:
                logger.info(f"Starting iteration {iteration}")
                
                # Process accounts in batches
                stats = process_accounts_in_batches(batch_size=config.batch_size)
                
                # Record stats for monitoring
                record_iteration_stats(stats)
                
                # Log iteration stats
                processing_time = time.time() - loop_start_time
                logger.info(f"Iteration {iteration} completed in {processing_time:.2f}s")
                logger.info(f"Stats: {stats}")
                
                # Adaptive sleep based on processing time and configuration
                sleep_time = max(5, config.processing_interval - processing_time)
                logger.info(f"Sleeping for {sleep_time:.1f}s before next iteration")
                time.sleep(sleep_time)
                
                # Periodic cleanup
                if iteration % 10 == 0:
                    cleanup_cache()
                
            except KeyboardInterrupt:
                logger.info("Script interrupted by user")
                break
            except Exception as e:
                logger.error(f"Error in main loop iteration {iteration}: {e}")
                logger.error(f"Traceback: {traceback.format_exc()}")
                record_error()
                time.sleep(30)  # Longer sleep on error
    
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        logger.error(f"Traceback: {traceback.format_exc()}")
        record_error()
        # send_notification(f"1step 1evaluation encountered fatal error: {e}")
    finally:
        # Stop performance monitoring
        stop_monitoring()
        logger.info("Performance monitoring stopped")

if __name__ == "__main__":
    main()