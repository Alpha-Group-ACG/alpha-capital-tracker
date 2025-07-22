#!/usr/bin/env python3
"""
Unified entry-point for running account processors for any platform, step, and phase.
Usage:
    python run.py --platform mt5 --step-type 1step --phase evaluation
    python run.py --platform ctrader --step-type 2step --phase funded
    python run.py --platform dxtrade --step-type 3step --phase verification
    python run.py --platform tradelocker --step-type 1step --phase funded
"""
import sys
import subprocess
import argparse

PLATFORMS = ["mt5", "ctrader", "dxtrade", "tradelocker"]
STEP_TYPES = ["1step", "2step", "3step"]
PHASES = ["evaluation", "verification", "verification2", "funded"]

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Unified runner for all platforms, steps, and phases.")
    parser.add_argument("--platform", required=True, choices=PLATFORMS, help="Trading platform")
    parser.add_argument("--step-type", required=True, choices=STEP_TYPES, help="Step type")
    parser.add_argument("--phase", required=True, choices=PHASES, help="Phase")
    args = parser.parse_args()

    cmd = [
        sys.executable,
        "scripts/MT5/account_processor.py",
        "--step-type", args.step_type,
        "--phase", args.phase,
        "--platform", args.platform
    ]

    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(f"Error running processor: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nProcess interrupted by user.")
        sys.exit(0) 