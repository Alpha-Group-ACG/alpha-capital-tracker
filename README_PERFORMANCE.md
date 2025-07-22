# Unified Runner for Account Processors

## 🚀 New Usage

You can now run any platform, step, and phase with a single command using the new `run.py` script at the project root:

```
python run.py --platform mt5 --step-type 1step --phase evaluation
python run.py --platform ctrader --step-type 2step --phase funded
python run.py --platform dxtrade --step-type 3step --phase verification
python run.py --platform tradelocker --step-type 1step --phase funded
```

- `--platform` can be one of: `mt5`, `ctrader`, `dxtrade`, `tradelocker`
- `--step-type` can be one of: `1step`, `2step`, `3step`
- `--phase` can be one of: `evaluation`, `verification`, `verification2`, `funded`

This script delegates to the unified processor in `scripts/MT5/account_processor.py`.

## 🛑 Deprecated Scripts

The following scripts are now deprecated and can be removed:
- `scripts/MT5/run_1step_evaluation.py`
- `scripts/MT5/run_1step_funded.py`
- `scripts/MT5/run_2step_evaluation.py`
- `scripts/MT5/run_2step_verification.py`
- `scripts/MT5/run_2step_funded.py`
- `scripts/MT5/run_3step_evaluation.py`
- `scripts/MT5/run_3step_verification.py`
- `scripts/MT5/run_3step_verification2.py`
- `scripts/MT5/run_3step_funded.py`
- `scripts/MT5/run_ctrader_evaluation.py`
- `scripts/MT5/run_ctrader_all.py`
- `scripts/MT5/run_dxtrade_evaluation.py`
- `scripts/MT5/run_dxtrade_all.py`
- `scripts/MT5/run_tradelocker_evaluation.py`
- `scripts/MT5/run_tradelocker_all.py`

Please use `run.py` for all future runs. 