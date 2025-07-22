#!/usr/bin/env python3
"""
Convenience script to run processors for all platforms (MT5, cTrader, DXTrade, TradeLocker)
for all step types and phases
"""
import sys
import os
import subprocess

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def main():
    """Run processors for all platforms and configurations"""
    print("Starting processors for all platforms (MT5, cTrader, DXTrade, TradeLocker)...")
    print("This will run processors for all step types and phases across all platforms.")
    
    # Run launcher with all platforms and all step types
    cmd = [
        sys.executable,
        "scripts/MT5/launcher.py",
        "--platforms", "mt5", "ctrader", "dxtrade", "tradelocker",
        "--step-types", "1step", "2step", "3step"
    ]
    
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(f"Error running all platform processors: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nStopping all platform processors...")
        # Stop all processors
        stop_cmd = [
            sys.executable,
            "scripts/MT5/launcher.py",
            "--stop-all"
        ]
        subprocess.run(stop_cmd)

if __name__ == "__main__":
    main() 