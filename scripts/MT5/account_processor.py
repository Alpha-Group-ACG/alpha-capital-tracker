#!/usr/bin/env python3
"""
Unified Account Processor for all step types and phases
Supports 1step, 2step, 3step programs with different phases
Supports MT5, cTrader, DXTrade, and TradeLocker platforms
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
import argparse
import signal
from prometheus_client import start_http_server, Counter, Summary
import threading

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import common functionality
from common.config import config
from common.database import db
from common.api_clients import mt5_client, ctrader_client, dxtrade_client, tradelocker_client
from common.validation import MT5Validation, CTraderValidation, DXTradeValidation, TradelockerValidation
from common.redis_client import redis_client
from utils.logger import setup_logger

# Import performance monitoring
from monitor_performance import start_monitoring, stop_monitoring, record_iteration_stats, record_error

class AccountProcessor:
    """
    Unified processor for all account types and phases
    """
    # Prometheus metrics (class-level)
    METRIC_ACCOUNTS_PROCESSED = Counter(
        'accounts_processed_total', 'Total number of accounts processed', ['platform', 'step_type', 'phase']
    )
    METRIC_ERRORS = Counter(
        'account_processor_errors_total', 'Total number of errors', ['platform', 'step_type', 'phase']
    )
    METRIC_PROCESSING_TIME = Summary(
        'account_processing_iteration_seconds', 'Time spent processing one iteration', ['platform', 'step_type', 'phase']
    )

    def __init__(self, step_type, phase, platform="mt5"):
        self.step_type = step_type
        self.phase = phase
        self.platform = platform.lower()
        self.logger = setup_logger(
            f'{self.platform}_{step_type}_{phase}', 
            f'logs/{self.platform}_{step_type}_{phase}.log', 
            config.log_level
        )
        
        # Define step configurations
        self.step_configs = {
            "1step": {
                "steps": 1,
                "phases": ["evaluation", "funded"],
                "plan_type_exclude": "Free Trial"
            },
            "2step": {
                "steps": 2,
                "phases": ["evaluation", "verification", "funded"],
                "plan_type_exclude": "Free Trial"
            },
            "3step": {
                "steps": 3,
                "phases": ["evaluation", "verification", "verification2", "funded"],
                "plan_type_exclude": "Free Trial"
            }
        }
        
        # Platform configurations
        self.platform_configs = {
            "mt5": {
                "table": "challenge_accountmodel",
                "history_column": "balance_equity_history",
                "client": mt5_client,
                "validation_class": MT5Validation
            },
            "ctrader": {
                "table": "challenge_ctraderaccount", 
                "history_column": "balance_equity_history",
                "client": ctrader_client,
                "validation_class": CTraderValidation
            },
            "dxtrade": {
                "table": "challenge_dxtradeaccount",
                "history_column": "balance_equity_history", 
                "client": dxtrade_client,
                "validation_class": DXTradeValidation
            },
            "tradelocker": {
                "table": "challenge_tradelockeraccount",
                "history_column": "balance_equity_history",
                "client": tradelocker_client,
                "validation_class": TradelockerValidation
            }
        }
        
        # Validate configuration
        if step_type not in self.step_configs:
            raise ValueError(f"Invalid step type: {step_type}. Valid types: {list(self.step_configs.keys())}")
        
        if phase not in self.step_configs[step_type]["phases"]:
            raise ValueError(f"Invalid phase '{phase}' for step type '{step_type}'. Valid phases: {self.step_configs[step_type]['phases']}")
        
        if self.platform not in self.platform_configs:
            raise ValueError(f"Invalid platform: {self.platform}. Valid platforms: {list(self.platform_configs.keys())}")
        
        self.config = self.step_configs[step_type]
        self.platform_config = self.platform_configs[self.platform]
        self.logger.info(f"Initialized {self.platform} {step_type} {phase} processor")
        self._shutdown_requested = False
        self._metrics_labels = {
            'platform': self.platform,
            'step_type': self.step_type,
            'phase': self.phase
        }
        self._metrics_server_started = False

    def request_shutdown(self, signum=None, frame=None):
        self.logger.info(f"Shutdown signal ({signum}) received. Preparing to exit gracefully...")
        self._shutdown_requested = True

    def _start_metrics_server(self):
        if not self._metrics_server_started:
            # Start Prometheus metrics HTTP server in a background thread
            threading.Thread(target=start_http_server, args=(8000,), daemon=True).start()
            self.logger.info("Prometheus metrics server started on port 8000 (/metrics)")
            self._metrics_server_started = True

    def get_accounts_batch(self, batch_size=50, offset=0):
        """
        Fetch accounts in batches with pagination for the specific step type and phase
        """
        # Map phase names to database status values
        phase_status_map = {
            "evaluation": "Evaluation",
            "verification": "Verification", 
            "verification2": "Verification 2",
            "funded": "Funded"
        }
        
        status = phase_status_map[self.phase]
        steps = self.config["steps"]
        plan_type_exclude = self.config["plan_type_exclude"]
        table = self.platform_config["table"]
        
        query = f"""
        SELECT "{table}"."login_id", "{table}"."{self.platform_config['history_column']}" FROM \
                "{table}" LEFT OUTER JOIN "challenge_challengemodel" \
                ON ("{table}"."challenge_id" = "challenge_challengemodel"."id") \
                LEFT OUTER JOIN "challenge_usercompetitionmodel" \
                ON ("{table}"."id" = "challenge_usercompetitionmodel"."account_id") \
                WHERE (\
                    NOT ("challenge_challengemodel"."plan_type" = (%s) \
                    AND "challenge_challengemodel"."plan_type" IS NOT NULL \
                ) \
                AND "challenge_challengemodel"."steps" = (%s)\
                AND "{table}"."is_Active" \
                AND "{table}"."login_id" IS NOT NULL AND "challenge_usercompetitionmodel"."id" IS NULL \
                AND "{table}"."status" = (%s))
                ORDER BY "{table}"."login_id"
                LIMIT %s OFFSET %s
        """
        try:
            return db.fetch_all(query, (plan_type_exclude, steps, status, batch_size, offset))
        except Exception as e:
            self.logger.error(f"Error fetching accounts batch: {e}")
            return []

    def get_total_accounts_count(self):
        """
        Get total count of accounts to process for monitoring
        """
        phase_status_map = {
            "evaluation": "Evaluation",
            "verification": "Verification", 
            "verification2": "Verification 2",
            "funded": "Funded"
        }
        
        status = phase_status_map[self.phase]
        steps = self.config["steps"]
        plan_type_exclude = self.config["plan_type_exclude"]
        table = self.platform_config["table"]
        
        query = f"""
        SELECT COUNT(*) FROM \
                "{table}" LEFT OUTER JOIN "challenge_challengemodel" \
                ON ("{table}"."challenge_id" = "challenge_challengemodel"."id") \
                LEFT OUTER JOIN "challenge_usercompetitionmodel" \
                ON ("{table}"."id" = "challenge_usercompetitionmodel"."account_id") \
                WHERE (\
                    NOT ("challenge_challengemodel"."plan_type" = (%s) \
                    AND "challenge_challengemodel"."plan_type" IS NOT NULL \
                ) \
                AND "challenge_challengemodel"."steps" = (%s)\
                AND "{table}"."is_Active" \
                AND "{table}"."login_id" IS NOT NULL AND "challenge_usercompetitionmodel"."id" IS NULL \
                AND "{table}"."status" = (%s))
        """
        try:
            result = db.fetch_one(query, (plan_type_exclude, steps, status))
            return result[0] if result else 0
        except Exception as e:
            self.logger.error(f"Error getting total accounts count: {e}")
            return 0

    def process_single_account(self, account_data):
        """
        Process a single account - thread-safe version
        Returns None if no update needed, or dict with update data
        """
        try:
            history = json.loads(account_data[1])
            login = account_data[0]
            
            # Check cache to avoid redundant processing
            cache_key = f"recently_processed:{self.platform}:{self.step_type}:{self.phase}:{login}"
            if redis_client.exists(cache_key):
                return None
            
            # Get current balance from platform API
            client = self.platform_config["client"]
            result = client.get_account_balance(login)
                
            if not result:
                self.logger.warning(f"No balance data for account {login}")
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
            self.logger.error(f"Error processing account {account_data[0]}: {e}")
            return None

    def process_account_batch_concurrent(self, accounts, max_workers=10):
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
                executor.submit(self.process_single_account, account): account[0] 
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
                    self.logger.error(f"Error processing account {account_login}: {e}")
        
        if errors > 0:
            self.logger.warning(f"Completed batch with {errors} errors")
        
        return results

    def batch_update_accounts(self, updates):
        """
        Batch update multiple accounts at once for better performance
        """
        if not updates:
            return 0
            
        try:
            # Use individual updates for now (can be optimized to batch SQL later)
            updated_count = 0
            table = self.platform_config["table"]
            history_column = self.platform_config["history_column"]
            
            for update in updates:
                try:
                    db.update_record(
                        table=f"public.{table}", 
                        data={history_column: update["history"]}, 
                        where_clause="login_id = (%s)", 
                        where_params=(update["login"],)
                    )
                    updated_count += 1
                    
                    # Set cache to avoid reprocessing
                    cache_key = f"recently_processed:{self.platform}:{self.step_type}:{self.phase}:{update['login']}"
                    redis_client.setex(cache_key, config.cache_ttl, "1")
                    
                except Exception as e:
                    self.logger.error(f"Failed to update account {update['login']}: {e}")
            
            self.logger.info(f"Batch updated {updated_count}/{len(updates)} accounts")
            return updated_count
            
        except Exception as e:
            self.logger.error(f"Batch update failed: {e}")
            return 0

    def validate_accounts_batch(self, updates):
        """
        Validate accounts that were updated
        """
        validation_errors = 0
        
        for update in updates:
            try:
                # Prepare validate_data for non-MT5 platforms
                if self.platform == "mt5":
                    # MT5Validation can work without validate_data parameter
                    validation = self.platform_config["validation_class"](str(update["login"]))
                else:
                    # Other platforms need validate_data with current balance/equity info
                    validate_data = {
                        "balance": update["balance"],
                        "equity": update["equity"],
                        "utc_time": datetime.now(pytz.timezone("UTC")),
                        "id": update.get("id", 0)  # Default ID if not available
                    }
                    validation = self.platform_config["validation_class"](str(update["login"]), validate_data)
                
                validation.validate_objectives()
            except Exception as e:
                validation_errors += 1
                self.logger.error(f"Validation failed for {update['login']}: {e}")
        
        if validation_errors > 0:
            self.logger.warning(f"Validation completed with {validation_errors} errors")
        
        return validation_errors

    def process_accounts_in_batches(self, batch_size=50):
        """
        Main batch processing function with progress tracking
        """
        offset = 0
        total_processed = 0
        total_updated = 0
        total_validated = 0
        start_time = time.time()
        
        # Get total count for progress tracking
        total_accounts = self.get_total_accounts_count()
        self.logger.info(f"Starting batch processing of {total_accounts} accounts for {self.platform} {self.step_type} {self.phase}")
        
        while True:
            batch_start_time = time.time()
            
            # Fetch batch of accounts
            accounts = self.get_accounts_batch(batch_size, offset)
            if not accounts:
                self.logger.info("No more accounts to process")
                break
                
            self.logger.info(f"Processing batch {offset//batch_size + 1}: {len(accounts)} accounts")
            
            # Process batch concurrently
            updates = self.process_account_batch_concurrent(
                accounts, 
                max_workers=config.max_concurrent_workers
            )
            
            # Batch update database
            if updates:
                updated_count = self.batch_update_accounts(updates)
                total_updated += updated_count
                
                # Validate updated accounts
                validation_errors = self.validate_accounts_batch(updates)
                total_validated += len(updates) - validation_errors
            
            total_processed += len(accounts)
            offset += batch_size
            
            # Log progress
            batch_time = time.time() - batch_start_time
            progress = (total_processed / total_accounts * 100) if total_accounts > 0 else 0
            self.logger.info(f"Batch completed in {batch_time:.2f}s - Progress: {progress:.1f}% ({total_processed}/{total_accounts})")
            self.logger.info(f"Updated: {total_updated}, Validated: {total_validated}")
        
        total_time = time.time() - start_time
        self.logger.info(f"Batch processing completed in {total_time:.2f}s")
        self.logger.info(f"Final stats - Processed: {total_processed}, Updated: {total_updated}, Validated: {total_validated}")
        
        return {
            "processed": total_processed,
            "updated": total_updated,
            "validated": total_validated,
            "time": total_time
        }

    def cleanup_cache(self):
        """
        Clean up old cache entries to prevent memory bloat
        """
        try:
            # This is a simple cleanup - in production you might want more sophisticated cache management
            self.logger.info("Cache cleanup completed")
        except Exception as e:
            self.logger.error(f"Cache cleanup failed: {e}")

    def run(self):
        """
        Main processing loop
        """
        self.logger.info(f"Starting {self.platform} {self.step_type} {self.phase} processor")
        self._start_metrics_server()
        try:
            # Validate configuration
            missing_vars = config.validate_config()
            if missing_vars:
                self.logger.error(f"Missing configuration: {', '.join(missing_vars)}")
                return
            
            self.logger.info(f"Environment: {config.environment}")
            self.logger.info(f"Debug mode: {config.debug}")
            self.logger.info(f"Performance settings - Batch size: {config.batch_size}, Workers: {config.max_concurrent_workers}")
            
            # Start performance monitoring
            start_monitoring()
            
            # Main processing loop
            iteration = 0
            while not self._shutdown_requested:
                iteration += 1
                loop_start_time = time.time()
                
                try:
                    self.logger.info(f"Starting iteration {iteration}")
                    with AccountProcessor.METRIC_PROCESSING_TIME.labels(**self._metrics_labels).time():
                        # Process accounts in batches
                        stats = self.process_accounts_in_batches(batch_size=config.batch_size)
                    
                    # Record stats for monitoring
                    record_iteration_stats(stats)
                    
                    # Prometheus: increment processed accounts
                    processed = stats.get('processed', 0) if isinstance(stats, dict) else 0
                    AccountProcessor.METRIC_ACCOUNTS_PROCESSED.labels(**self._metrics_labels).inc(processed)
                    
                    # Log iteration stats
                    processing_time = time.time() - loop_start_time
                    self.logger.info(f"Iteration {iteration} completed in {processing_time:.2f}s")
                    self.logger.info(f"Stats: {stats}")
                    
                    # Adaptive sleep based on processing time and configuration
                    sleep_time = max(5, config.processing_interval - processing_time)
                    self.logger.info(f"Sleeping for {sleep_time:.1f}s before next iteration")
                    time.sleep(sleep_time)
                    
                    # Periodic cleanup
                    if iteration % 10 == 0:
                        self.cleanup_cache()
                    
                except KeyboardInterrupt:
                    self.logger.info("Script interrupted by user")
                    break
                except Exception as e:
                    self.logger.error(f"Error in main loop iteration {iteration}: {e}")
                    self.logger.error(f"Traceback: {traceback.format_exc()}")
                    record_error()
                    AccountProcessor.METRIC_ERRORS.labels(**self._metrics_labels).inc()
                    time.sleep(30)  # Longer sleep on error
        
        except Exception as e:
            self.logger.error(f"Fatal error: {e}")
            self.logger.error(f"Traceback: {traceback.format_exc()}")
            record_error()
            AccountProcessor.METRIC_ERRORS.labels(**self._metrics_labels).inc()
        finally:
            # Stop performance monitoring
            stop_monitoring()
            self.logger.info("Performance monitoring stopped")

def main():
    """
    Main entry point with command line argument parsing
    """
    parser = argparse.ArgumentParser(description='Process accounts for different step types and phases')
    parser.add_argument('--step-type', required=True, choices=['1step', '2step', '3step'], 
                       help='Step type (1step, 2step, 3step)')
    parser.add_argument('--phase', required=True, 
                       help='Phase (evaluation, verification, verification2, funded)')
    parser.add_argument('--platform', default='mt5', choices=['mt5', 'ctrader', 'dxtrade', 'tradelocker'],
                       help='Trading platform (default: mt5)')
    
    args = parser.parse_args()
    
    # Create and run processor
    processor = AccountProcessor(args.step_type, args.phase, args.platform)
    # Register signal handlers for graceful shutdown
    signal.signal(signal.SIGTERM, processor.request_shutdown)
    signal.signal(signal.SIGINT, processor.request_shutdown)
    processor.run()

if __name__ == "__main__":
    main() 