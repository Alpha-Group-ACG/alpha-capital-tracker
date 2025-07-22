#!/usr/bin/env python3
"""
Launcher script for running multiple account processors simultaneously
Supports running all step types and phases in parallel
"""
import sys
import os
import time
import json
import argparse
import subprocess
import threading
from datetime import datetime
import signal
import psutil

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config import config
from utils.logger import setup_logger

logger = setup_logger('launcher', 'logs/launcher.log', config.log_level)

class ProcessorLauncher:
    """
    Launcher for managing multiple account processors
    """
    
    def __init__(self):
        self.processes = {}
        self.running = False
        
        # Define all possible configurations
        self.configurations = {
            "1step": ["evaluation", "funded"],
            "2step": ["evaluation", "verification", "funded"],
            "3step": ["evaluation", "verification", "verification2", "funded"]
        }
        
        # Supported platforms
        self.platforms = ["mt5", "ctrader", "dxtrade", "tradelocker"]
    
    def start_processor(self, step_type, phase, platform="mt5"):
        """
        Start a single processor process
        """
        try:
            cmd = [
                sys.executable, 
                "scripts/MT5/account_processor.py",
                "--step-type", step_type,
                "--phase", phase,
                "--platform", platform
            ]
            
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
            
            key = f"{platform}_{step_type}_{phase}"
            self.processes[key] = {
                "process": process,
                "step_type": step_type,
                "phase": phase,
                "platform": platform,
                "start_time": datetime.now(),
                "cmd": cmd
            }
            
            logger.info(f"Started processor: {key} (PID: {process.pid})")
            return process
            
        except Exception as e:
            logger.error(f"Failed to start processor {step_type} {phase} {platform}: {e}")
            return None
    
    def stop_processor(self, key):
        """
        Stop a single processor process
        """
        if key in self.processes:
            proc_info = self.processes[key]
            process = proc_info["process"]
            
            try:
                # Try graceful termination first
                process.terminate()
                process.wait(timeout=10)
                logger.info(f"Gracefully stopped processor: {key}")
            except subprocess.TimeoutExpired:
                # Force kill if graceful termination fails
                process.kill()
                logger.warning(f"Force killed processor: {key}")
            except Exception as e:
                logger.error(f"Error stopping processor {key}: {e}")
            
            del self.processes[key]
    
    def stop_all_processors(self):
        """
        Stop all running processors
        """
        logger.info("Stopping all processors...")
        keys = list(self.processes.keys())
        for key in keys:
            self.stop_processor(key)
        logger.info("All processors stopped")
    
    def start_all_processors(self, platforms=None, step_types=None):
        """
        Start processors for all configurations
        """
        if platforms is None:
            platforms = ["mt5"]  # Default to MT5 only
        
        if step_types is None:
            step_types = list(self.configurations.keys())
        
        logger.info(f"Starting processors for platforms: {platforms}, step types: {step_types}")
        
        for platform in platforms:
            for step_type in step_types:
                if step_type in self.configurations:
                    for phase in self.configurations[step_type]:
                        self.start_processor(step_type, phase, platform)
                        time.sleep(1)  # Small delay between starts
    
    def monitor_processes(self):
        """
        Monitor running processes and restart failed ones
        """
        while self.running:
            try:
                for key, proc_info in list(self.processes.items()):
                    process = proc_info["process"]
                    
                    # Check if process is still running
                    if process.poll() is not None:
                        logger.warning(f"Processor {key} has stopped (exit code: {process.returncode})")
                        
                        # Restart the process
                        logger.info(f"Restarting processor: {key}")
                        self.stop_processor(key)
                        time.sleep(2)  # Wait before restart
                        self.start_processor(
                            proc_info["step_type"], 
                            proc_info["phase"], 
                            proc_info["platform"]
                        )
                
                time.sleep(30)  # Check every 30 seconds
                
            except Exception as e:
                logger.error(f"Error in process monitoring: {e}")
                time.sleep(30)
    
    def get_status(self):
        """
        Get status of all processes
        """
        status = {}
        for key, proc_info in self.processes.items():
            process = proc_info["process"]
            status[key] = {
                "pid": process.pid,
                "running": process.poll() is None,
                "exit_code": process.returncode if process.poll() is not None else None,
                "start_time": proc_info["start_time"].isoformat(),
                "uptime": str(datetime.now() - proc_info["start_time"]),
                "step_type": proc_info["step_type"],
                "phase": proc_info["phase"],
                "platform": proc_info["platform"]
            }
        return status
    
    def print_status(self):
        """
        Print current status of all processes
        """
        status = self.get_status()
        if not status:
            print("No processors running")
            return
        
        print(f"\n{'='*80}")
        print("PROCESSOR STATUS")
        print(f"{'='*80}")
        print(f"{'Processor':<30} {'PID':<8} {'Status':<10} {'Uptime':<15} {'Exit Code':<10}")
        print(f"{'-'*80}")
        
        for key, info in status.items():
            status_str = "RUNNING" if info["running"] else "STOPPED"
            exit_code = str(info["exit_code"]) if info["exit_code"] is not None else "N/A"
            print(f"{key:<30} {info['pid']:<8} {status_str:<10} {info['uptime']:<15} {exit_code:<10}")
        
        print(f"{'='*80}")
    
    def run(self, platforms=None, step_types=None, monitor=True):
        """
        Main launcher run method
        """
        self.running = True
        
        try:
            # Start all processors
            self.start_all_processors(platforms, step_types)
            
            # Start monitoring thread
            if monitor:
                monitor_thread = threading.Thread(target=self.monitor_processes, daemon=True)
                monitor_thread.start()
            
            # Main loop
            while self.running:
                try:
                    time.sleep(60)  # Print status every minute
                    self.print_status()
                except KeyboardInterrupt:
                    logger.info("Received interrupt signal")
                    break
                except Exception as e:
                    logger.error(f"Error in main loop: {e}")
        
        except Exception as e:
            logger.error(f"Fatal error in launcher: {e}")
        finally:
            self.stop_all_processors()
            self.running = False

def signal_handler(signum, frame):
    """Handle interrupt signals"""
    logger.info(f"Received signal {signum}")
    if hasattr(signal_handler, 'launcher'):
        signal_handler.launcher.running = False

def main():
    """
    Main entry point with command line argument parsing
    """
    parser = argparse.ArgumentParser(description='Launch multiple account processors')
    parser.add_argument('--platforms', nargs='+', choices=['mt5', 'ctrader', 'dxtrade', 'tradelocker'], 
                       default=['mt5'], help='Platforms to process (default: mt5)')
    parser.add_argument('--step-types', nargs='+', choices=['1step', '2step', '3step'], 
                       default=['1step', '2step', '3step'], help='Step types to process')
    parser.add_argument('--no-monitor', action='store_true', 
                       help='Disable automatic process monitoring and restart')
    parser.add_argument('--status', action='store_true', 
                       help='Show status of running processes and exit')
    parser.add_argument('--stop-all', action='store_true', 
                       help='Stop all running processors and exit')
    
    args = parser.parse_args()
    
    launcher = ProcessorLauncher()
    
    # Set up signal handlers
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    signal_handler.launcher = launcher
    
    if args.status:
        launcher.print_status()
        return
    
    if args.stop_all:
        launcher.stop_all_processors()
        return
    
    # Start launcher
    logger.info("Starting account processor launcher")
    launcher.run(
        platforms=args.platforms,
        step_types=args.step_types,
        monitor=not args.no_monitor
    )

if __name__ == "__main__":
    main() 