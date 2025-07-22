#!/usr/bin/env python3
"""
Performance monitoring script for the optimized evaluation process
"""
import sys
import os
import time
import json
from datetime import datetime, timedelta
import psutil
import threading

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config import config
from common.redis_client import redis_client
from utils.logger import setup_logger

logger = setup_logger('performance_monitor', 'logs/performance_monitor.log', config.log_level)

class PerformanceMonitor:
    def __init__(self):
        self.metrics = {
            'start_time': time.time(),
            'iterations': 0,
            'total_accounts_processed': 0,
            'total_accounts_updated': 0,
            'total_accounts_validated': 0,
            'total_processing_time': 0,
            'errors': 0,
            'last_iteration_time': 0,
            'peak_memory_usage': 0,
            'current_memory_usage': 0
        }
        self.running = False
        self.monitor_thread = None
    
    def start_monitoring(self):
        """Start the monitoring thread"""
        self.running = True
        self.monitor_thread = threading.Thread(target=self._monitor_loop)
        self.monitor_thread.daemon = True
        self.monitor_thread.start()
        logger.info("Performance monitoring started")
    
    def stop_monitoring(self):
        """Stop the monitoring thread"""
        self.running = False
        if self.monitor_thread:
            self.monitor_thread.join()
        logger.info("Performance monitoring stopped")
    
    def _monitor_loop(self):
        """Main monitoring loop"""
        while self.running:
            try:
                self._update_metrics()
                self._log_metrics()
                time.sleep(60)  # Update every minute
            except Exception as e:
                logger.error(f"Error in monitoring loop: {e}")
    
    def _update_metrics(self):
        """Update current metrics"""
        process = psutil.Process()
        memory_info = process.memory_info()
        
        self.metrics['current_memory_usage'] = memory_info.rss / 1024 / 1024  # MB
        self.metrics['peak_memory_usage'] = max(
            self.metrics['peak_memory_usage'], 
            self.metrics['current_memory_usage']
        )
        
        # Get Redis stats
        try:
            redis_info = redis_client.redis_client.info()
            self.metrics['redis_connected_clients'] = redis_info.get('connected_clients', 0)
            self.metrics['redis_used_memory'] = redis_info.get('used_memory_human', '0B')
        except Exception as e:
            logger.warning(f"Could not get Redis stats: {e}")
    
    def _log_metrics(self):
        """Log current metrics"""
        uptime = time.time() - self.metrics['start_time']
        uptime_str = str(timedelta(seconds=int(uptime)))
        
        logger.info(f"=== Performance Metrics ===")
        logger.info(f"Uptime: {uptime_str}")
        logger.info(f"Iterations: {self.metrics['iterations']}")
        logger.info(f"Accounts Processed: {self.metrics['total_accounts_processed']}")
        logger.info(f"Accounts Updated: {self.metrics['total_accounts_updated']}")
        logger.info(f"Accounts Validated: {self.metrics['total_accounts_validated']}")
        logger.info(f"Total Processing Time: {self.metrics['total_processing_time']:.2f}s")
        logger.info(f"Last Iteration Time: {self.metrics['last_iteration_time']:.2f}s")
        logger.info(f"Errors: {self.metrics['errors']}")
        logger.info(f"Memory Usage: {self.metrics['current_memory_usage']:.1f}MB (Peak: {self.metrics['peak_memory_usage']:.1f}MB)")
        
        # Calculate rates
        if uptime > 0:
            accounts_per_second = self.metrics['total_accounts_processed'] / uptime
            iterations_per_hour = (self.metrics['iterations'] / uptime) * 3600
            logger.info(f"Processing Rate: {accounts_per_second:.2f} accounts/sec")
            logger.info(f"Iteration Rate: {iterations_per_hour:.2f} iterations/hour")
    
    def record_iteration(self, stats):
        """Record metrics from a completed iteration"""
        self.metrics['iterations'] += 1
        self.metrics['total_accounts_processed'] += stats.get('processed', 0)
        self.metrics['total_accounts_updated'] += stats.get('updated', 0)
        self.metrics['total_accounts_validated'] += stats.get('validated', 0)
        self.metrics['total_processing_time'] += stats.get('time', 0)
        self.metrics['last_iteration_time'] = stats.get('time', 0)
    
    def record_error(self):
        """Record an error occurrence"""
        self.metrics['errors'] += 1
    
    def get_summary(self):
        """Get a summary of all metrics"""
        uptime = time.time() - self.metrics['start_time']
        return {
            'uptime_seconds': uptime,
            'uptime_formatted': str(timedelta(seconds=int(uptime))),
            'iterations': self.metrics['iterations'],
            'total_accounts_processed': self.metrics['total_accounts_processed'],
            'total_accounts_updated': self.metrics['total_accounts_updated'],
            'total_accounts_validated': self.metrics['total_accounts_validated'],
            'total_processing_time': self.metrics['total_processing_time'],
            'average_iteration_time': self.metrics['total_processing_time'] / max(self.metrics['iterations'], 1),
            'accounts_per_second': self.metrics['total_accounts_processed'] / max(uptime, 1),
            'errors': self.metrics['errors'],
            'peak_memory_usage_mb': self.metrics['peak_memory_usage'],
            'current_memory_usage_mb': self.metrics['current_memory_usage']
        }

# Global monitor instance
performance_monitor = PerformanceMonitor()

def start_monitoring():
    """Start the performance monitor"""
    performance_monitor.start_monitoring()

def stop_monitoring():
    """Stop the performance monitor"""
    performance_monitor.stop_monitoring()

def record_iteration_stats(stats):
    """Record stats from a completed iteration"""
    performance_monitor.record_iteration(stats)

def record_error():
    """Record an error occurrence"""
    performance_monitor.record_error()

def get_performance_summary():
    """Get current performance summary"""
    return performance_monitor.get_summary()

if __name__ == "__main__":
    # Test the monitoring functionality
    print("Performance Monitor Test")
    print("========================")
    
    monitor = PerformanceMonitor()
    monitor.start_monitoring()
    
    # Simulate some activity
    time.sleep(5)
    
    # Record some test stats
    test_stats = {
        'processed': 100,
        'updated': 25,
        'validated': 25,
        'time': 30.5
    }
    monitor.record_iteration(test_stats)
    
    time.sleep(5)
    
    # Get summary
    summary = monitor.get_summary()
    print(json.dumps(summary, indent=2))
    
    monitor.stop_monitoring() 