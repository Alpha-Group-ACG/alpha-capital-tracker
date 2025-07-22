from common.database import db
from common.api_clients import mt5_client, backend_client, ctrader_client, dxtrade_client, tradelocker_client
import json
import datetime
import pandas as pd
from datetime import timedelta
from common.utils import convert_to_mt5_server_time
import pickle
from common.config import REDIS_TTL
from common.config import config
from common.redis_client import redis_client
import math
from utils.logger import setup_logger
import pytz


class BaseValidation:
    def __init__(self, login):
        self.login = login
        self.STATUS_INPROGRESS = "In Progress"
        self.STATUS_SUCCESS = "Success"
        self.STATUS_FAILED = "Failed"
        self.EVAL_PHASE = "Evaluation"
        self.VERIFICATION_PHASE = "Verification"
        self.VERIFICATION2_PHASE = "Verification 2"
        self.FUNDED = "Funded"

class MT5Validation(BaseValidation):
    def __init__(self, login, validate_data):
        super().__init__(login)
        self.logger = setup_logger(f"{self.__class__.__name__}", f"logs/{self.__class__.__name__}.log", config.log_level)
        q = 'SELECT "challenge_challengemodel"."name", "challenge_challengemodel"."plan_type", "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss" , \
            "challenge_challengemodel"."Max_Daily_Loss", "challenge_accountmodel"."balance_equity_history", \
            "challenge_accountmodel"."balance_equity_storage", "challenge_accountmodel"."status", \
                "challenge_accountmodel"."is_consistent",\
                "challenge_challengemodel"."consistency_phase_1", \
                "challenge_challengemodel"."consistency_phase_2", \
                "challenge_challengemodel"."consistency_phase_3", \
                "challenge_challengemodel"."steps", \
                "challenge_challengemodel"."trailing_mll", \
                "challenge_challengemodel"."mininum_profit_days", \
                "challenge_accountmodel"."start_date"\
        FROM "challenge_accountmodel" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_accountmodel"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_accountmodel"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        (
            self.challenge_name,
            self.challenge_plan_type,
            self.ACCOUNT_SIZE,
            self.MAXLOSS,
            self.MAXDAILYLOSS,
            self.balance_equity_history,
            self.balance_equity_storage,
            self.status,
            self.is_consistent,
            self.consistency_phase_1,
            self.consistency_phase_2,
            self.consistency_phase_3,
            self.STEPS,
            self.TRAILING_MLL,
            self.MIN_PROFIT_DAYS,
            self.start_date
        ) = data
        self.ACCOUNT_SIZE = int(self.ACCOUNT_SIZE)
        self.MAXDAILYLOSS = int(self.MAXDAILYLOSS)
        self.MAXLOSS = int(self.MAXLOSS)
        self.DAILY_PROFIT_DAY_TARGET = 0.5
        try:
            self.deals = mt5_client.get_deals(self.login)
        except:
            self.deals = []
        self.validate_data = validate_data
    def close_account(self):
        mt5_client.close_orders_and_positions(self.login)
        mt5_client.read_only_state(self.login)
        backend_client.close_account(self.login)

    def get_day_wise_results(self):
        balance_equity_history = json.loads(self.balance_equity_history)
        df = pd.DataFrame(balance_equity_history)
        df["balance"] = df["balance"].astype(float)
        df["equity"] = df["equity"].astype(float)
        df["server_time_date"] = df["time"].apply(
            lambda row: convert_to_mt5_server_time(
                datetime.datetime.strptime(str(row).split("+")[0], f"%Y-%m-%d %H:%M:%S{(('.' in str(row).split('+')[0]) and '.%f') or ''}")
            ).date(),
        )
        return df
    
    def get_eod_data(self, date):
        date_dt = datetime.datetime.strptime(date, "%Y-%m-%d")
        dt_yesterday = (date_dt - timedelta(days=1)).date()
        cache_key = f"mt5:eod_data:{self.login}:{str(dt_yesterday)}"
        eod_balance = eod_equity = None
        eod_data = redis_client.get(cache_key)
        
        if eod_data:
            eod_data = pickle.loads(eod_data)
            eod_balance = eod_data["balance"]
            eod_equity = eod_data["equity"]
        else:
            q = 'SELECT "challenge_eodreport"."balance", "challenge_eodreport"."equity" FROM "challenge_eodreport" WHERE ("challenge_eodreport"."login_id" = (%s) AND ("challenge_eodreport"."time" AT TIME ZONE \'UTC\')::date = (%s))'
            data = db.fetch_one(q, (self.login, dt_yesterday))
            if data:
                eod_balance = float(data[0])
                eod_equity = float(data[1])
                if not eod_equity:
                    eod_equity = eod_balance
            else:
                df = self.get_day_wise_results()
                if not df[df["server_time_date"] == dt_yesterday].empty:
                    df1 = df[df["server_time_date"] == dt_yesterday]
                    eod_row = df1.tail(1)
                    eod_balance = float(eod_row.balance)
                    eod_equity = float(eod_row.equity)
                elif not df[df["server_time_date"] < dt_yesterday].empty:
                    df1 = df[df["server_time_date"] < dt_yesterday]
                    eod_row = df1.tail(1)
                    eod_balance = float(eod_row.balance)
                    eod_equity = float(eod_row.equity)
                else:
                    eod_balance = float(self.ACCOUNT_SIZE)
                    eod_equity = float(self.ACCOUNT_SIZE)
            try:
                redis_client.set(
                    name=cache_key,
                    value=pickle.dumps({"balance": eod_balance, "equity": eod_equity}),
                    ex=REDIS_TTL,
                )
            except:
                pass
        return (eod_balance, eod_equity)
    
    def check_mt5_drawdown(self):
        dd_type = ""
        breach = False
        breach_data = {}
        drawdown = 0
        for deal in self.deals:
            comment = deal.get("comment", None)
            if comment:
                comment = str(comment).strip()
                if "DLL" in comment:
                    # Extract values from DLL comment
                    parts = comment.split()
                    if len(parts) >= 4:
                        balance = float(parts[1])
                        equity = float(parts[2]) 
                        eod_balance = float(parts[3])
                        drawdown += deal["profit"] + deal["commission"] + deal["swap"]
                        time = deal.get("date", None)
                        time = convert_to_mt5_server_time(datetime.datetime.strptime(time, "%Y-%m-%dT%H:%M:%S.%f0%z"))
                        _, eod_equity = self.get_eod_data(str(time.date()))
                        dd_type = "dailyloss"
                        breach = True
                        breach_data = {
                            "balance": balance,
                            "equity": equity,
                            "time": str(time),
                            "eod_balance": eod_balance,
                            "eod_equity": eod_equity,
                            "dd_type": dd_type,
                            "drawdown": drawdown,
                            "breach": True
                        }
                elif "MLL" in comment:
                    # Extract values from MLL comment
                    parts = comment.split()
                    if len(parts) >= 4:
                        balance = float(parts[1])
                        equity = float(parts[2])
                        eod_balance = float(parts[3])
                        drawdown += deal["profit"] + deal["commission"] + deal["swap"]
                        time = deal.get("date", None)
                        time = convert_to_mt5_server_time(datetime.datetime.strptime(time, "%Y-%m-%dT%H:%M:%S.%f0%z"))
                        _, eod_equity = self.get_eod_data(str(time.date()))
                        dd_type = "maxloss"
                        breach = True
                        breach_data = {
                            "balance": balance,
                            "equity": equity,
                            "time": str(time),
                            "eod_balance": eod_balance,
                            "eod_equity": eod_equity,
                            "dd_type": dd_type,
                            "drawdown": drawdown,
                            "breach": True
                        }
                elif comment in ["Max daily loss breached", "Daily Loss Limit Violation"]:
                    dd_type = "dailyloss"
                    breach = True
                elif comment in ["Max loss breached", "Max Loss Limit Violation"]:
                    dd_type = "maxloss"
                    breach = True
        return (dd_type, breach, breach_data)

    def validate_drawdown(self):
        MINI_DRAWDOWN_CAP = self.ACCOUNT_SIZE - self.MAXLOSS
        MIN_MLL_CAP = 0
        MLL_MAX_BALANCE_THRESHOLD = self.ACCOUNT_SIZE + (
            (self.ACCOUNT_SIZE * self.TRAILING_MLL) / 100
        )
        MLL_CONSTANT_VALUE = (self.ACCOUNT_SIZE * self.TRAILING_MLL)/100

        eod_balance = self.ACCOUNT_SIZE
        min_daily_loss_cap = (
            (self.ACCOUNT_SIZE - self.MAXDAILYLOSS) / self.ACCOUNT_SIZE
        ) * 100
        if self.TRAILING_MLL:
            MIN_MLL_CAP = (
                self.ACCOUNT_SIZE * (100 - self.TRAILING_MLL)
            ) / 100

        # Convert balance_equity_history time to MT5 server tz
        balance_equity_history = json.loads(self.balance_equity_history)
        balance_equity=dict()
        df = pd.DataFrame(balance_equity_history)
        df["server_time_date"] = df["time"].apply( 
            lambda row: convert_to_mt5_server_time(
                datetime.datetime.strptime(row, f"%Y-%m-%d %H:%M:%S{(('.' in row) and '.%f') or ''}")
            ).date(),
        )
        df['balance'] = df['balance'].astype(float)
        df['equity'] = df['equity'].astype(float)
        df["highest_trailing_balance"] = (
            df["balance"].cummax().clip(upper=MLL_MAX_BALANCE_THRESHOLD)
        )

        last_be = df.iloc[df.shape[0]-1]
        balance_equity["equity"] = last_be.equity
        balance_equity["balance"] = last_be.balance
        balance_equity["time"] = last_be.time
        balance_equity["highest_trailing_balance"] = last_be.highest_trailing_balance
        todays_max_balance = last_be.highest_trailing_balance

        breached_at = ""
        context = {
            "is_disqualified": False,
            "breached_max_daily_loss": "",
            "breached_max_loss": 0.0,
            "breached_at": "",
            "status": self.STATUS_INPROGRESS,
            "account_type": self.status,
            "max_daily_loss": {
                "result": 0,
                "target": 0,
                "remaining": self.MAXDAILYLOSS,
                "status": self.STATUS_INPROGRESS,
            },
            "max_loss": {
                "result": 0,
                "target": self.MAXLOSS,
                "status": self.STATUS_INPROGRESS,
            },
            "mll": {
                "result": 0,
                "remaining": 0,
                "target": 0,
                "status": self.STATUS_INPROGRESS,
            },
        }
        if MIN_MLL_CAP:
            context["mll"] = {
                "result": 0,
                "remaining": (self.TRAILING_MLL * self.ACCOUNT_SIZE)/ 100,
                "target": (self.TRAILING_MLL * self.ACCOUNT_SIZE)/100,
                "status": self.STATUS_INPROGRESS,
            }

        try:
            date_dt = convert_to_mt5_server_time(
                datetime.datetime.strptime(
                    balance_equity["time"], f"%Y-%m-%d %H:%M:%S{(('.' in balance_equity['time']) and '.%f') or ''}"
                )
            )
        except:
            date_dt = convert_to_mt5_server_time(
                datetime.datetime.strptime(
                    balance_equity["time"], "%Y-%m-%d %H:%M:%S"
                )
            )
        
        date = str(date_dt.date())
        dt_yesterday = date_dt - timedelta(days=1)
        dt_yesterday = str(dt_yesterday.date())
        eod_balance, eod_equity = self.get_eod_data(str(date_dt.date()))
        # ====================================== 
        if self.STEPS in [1,3] or (self.challenge_plan_type == "Alpha pro" and "6%" in self.challenge_name):
            if eod_equity > eod_balance:
                eod_balance = eod_equity

        MIN_DD_CAP = (eod_balance * min_daily_loss_cap) / 100
        if self.TRAILING_MLL:
                MIN_MLL_CAP = (
                    self.TRAILING_MLL
                    and (
                        todays_max_balance - MLL_CONSTANT_VALUE
                    )
                )
        context["max_daily_loss"]["target"] = eod_balance - MIN_DD_CAP
        context["mll"]["target"] = todays_max_balance - MIN_MLL_CAP
        
        equity = balance_equity["equity"]
        balance = balance_equity["balance"]
        data_point = {
            "balance": balance,
            "equity": equity,
            "time": balance_equity["time"]
        }
        context["max_daily_loss"]["result"] = eod_balance - equity
        context["max_daily_loss"]["remaining"] = equity - MIN_DD_CAP

        context["mll"]["result"] = (
                0 if todays_max_balance - equity < 0 else todays_max_balance - equity
            )
        context["mll"]["remaining"] = equity - MIN_MLL_CAP
        context["mll"]["target"] = (MIN_MLL_CAP and (todays_max_balance - MIN_MLL_CAP)) or 0

        # Max loss validation
        context["max_loss"]["result"] = (
            0 if self.ACCOUNT_SIZE - equity < 0 else self.ACCOUNT_SIZE - equity
        )
        if equity < MINI_DRAWDOWN_CAP or balance < MINI_DRAWDOWN_CAP:
            if equity < MINI_DRAWDOWN_CAP:
                context["max_loss"]["result"] = self.ACCOUNT_SIZE - equity
            else:
                context["max_loss"]["result"] = self.ACCOUNT_SIZE - balance
            context["max_loss"]["status"] = self.STATUS_FAILED
            breached_at = json.dumps(data_point)
            context["breached_max_loss"] = context["max_loss"]["result"]
            context["is_disqualified"] = True

        # Max daily loss validation
        if equity < MIN_DD_CAP:
            breached_at = json.dumps(data_point)
            context["breached_max_daily_loss"] = context["max_daily_loss"][
                "result"
            ]
            context["max_daily_loss"]["status"] = self.STATUS_FAILED
            context["max_daily_loss"]["remaining"] = 0
            context["is_disqualified"] = True
            context["max_loss"]["result"] = (
                0
                if self.ACCOUNT_SIZE - equity < 0
                else self.ACCOUNT_SIZE - equity
            )
            context["breached_max_loss"] = context["max_loss"]["result"]

        # MLL validation
        if MIN_MLL_CAP and (equity < MIN_MLL_CAP or balance < MIN_MLL_CAP):
            breached_at = json.dumps(data_point)
            context["breached_mll"] = context["mll"]["result"]
            context["mll"]["status"] = self.STATUS_FAILED
            context["mll"]["remaining"] = 0
            context["is_disqualified"] = True
            context["breached_max_loss"] = context["max_loss"]["result"]

        # MT5 sync daily dd
        (dd_type, mt5_daily_dd) = self.check_mt5_drawdown()
        if mt5_daily_dd:
            if dd_type == "dailyloss":
                context["breached_max_daily_loss"] = MIN_DD_CAP
                context["max_daily_loss"]["status"] = self.STATUS_FAILED
                context["max_daily_loss"]["remaining"] = 0
                context["is_disqualified"] = True
                context["breached_max_loss"] = context["max_loss"]["result"]
            elif dd_type == "maxloss":
                context["breached_max_loss"] = MINI_DRAWDOWN_CAP
                context["max_loss"]["status"] = self.STATUS_FAILED
                context["max_loss"]["remaining"] = 0
                context["is_disqualified"] = True
                context["breached_max_daily_loss"] = context["max_daily_loss"]["result"]

        if context["is_disqualified"]:
            context["status"] = self.STATUS_FAILED
            context["breached_at"] = breached_at

        return context

    def validate_profit_target(self):
        q = 'SELECT "challenge_accountmodel"."status", "challenge_challengemodel"."Evaluation_Phase_1", \
            "challenge_challengemodel"."Evaluation_Phase_2", "challenge_challengemodel"."account_balance", "challenge_accountmodel"."balance_equity_history" FROM "challenge_accountmodel" LEFT OUTER JOIN \
            "challenge_challengemodel" ON ("challenge_accountmodel"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_accountmodel"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))

        status = data[0]
        eval1 = data[1]
        eval2 = data[2]
        account_size = int(data[3])
        balance_equity_history = json.loads(data[4])
        balance_equity_history = sorted(
            balance_equity_history,
            key=lambda x: datetime.datetime.strptime(
                x["time"].split(".")[0], "%Y-%m-%d %H:%M:%S"
            ),
        )

        equity = float(balance_equity_history[-1]["equity"])
        target = math.inf
        if status == "Evaluation":
            target = int(eval1)
        elif status in ["Verification", "Verification 2"]:
            target = int(eval2)
        elif status == "Funded":
            target = math.inf

        pnl = equity - account_size
        context = {"status": self.STATUS_INPROGRESS, "phase": status, "result": pnl}
        if pnl >= target:
            context["status"] = self.STATUS_SUCCESS
        return context
    
    def validate_trading_days(self):
        days = []
        for deal in self.deals:
            if deal["action"] in ["Buy", "Sell"]:
                day = str(
                    convert_to_mt5_server_time(
                        datetime.datetime.strptime(
                            deal["date"], "%Y-%m-%dT%H:%M:%S.%f0%z"
                        )
                    ).date()
                )
                if day not in days:
                    days.append(day)
        q = 'SELECT "challenge_challengemodel"."minimum_trading_days" FROM "challenge_accountmodel" \
            LEFT OUTER JOIN "challenge_challengemodel" ON ("challenge_accountmodel"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_accountmodel"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        minimum_trading_days = data[0]

        context = {"status": self.STATUS_INPROGRESS, "result": len(days)}
        if len(days) >= minimum_trading_days:
            context["status"] = self.STATUS_SUCCESS
        return context
    
    def consistency(self):
        if not self.is_consistent:
            return None
        if self.STEPS == 1:
            if self.status == self.EVAL_PHASE:
                return self.consistency_phase_1
            if self.status == self.FUNDED:
                return self.consistency_phase_2
        elif self.STEPS == 2:
            if self.status == self.EVAL_PHASE:
                return self.consistency_phase_1
            if self.status == self.VERIFICATION_PHASE:
                return self.consistency_phase_2
            if self.status == self.FUNDED:
                return self.consistency_phase_3
        elif self.STEPS == 3:
            if self.status == self.EVAL_PHASE:
                return self.consistency_phase_1
            if self.status == self.VERIFICATION_PHASE:
                return self.consistency_phase_2
            if self.status == self.VERIFICATION2_PHASE:
                return self.consistency_phase_3
            if self.status == self.FUNDED:
                return self.consistency_phase_3
        return None
    
    def check_consistency(self):
        consistency_threshold = self.consistency()
        if consistency_threshold:
            highest_profit = 0
            total_profit = 0
            trade_history = self.deals
            if not trade_history:
                return (0, 0, True)
            df = pd.DataFrame(trade_history)
            df.drop(df[df["action"] == "Balance"].index, inplace=True)
            total_profit = df["profit"].sum()
            df["server_time_date"] = df["date"].apply(
                    lambda row: convert_to_mt5_server_time(
                        datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%S.%f0%z")
                    ).date(),
                )
            grouped_df = df.groupby('server_time_date')['profit'].sum().reset_index()
            highest_profit = grouped_df["profit"].max()
            consistency = (total_profit and (highest_profit / total_profit) * 100) or 0
            return (
                consistency_threshold,
                consistency,
                consistency <= consistency_threshold,
            )
        return (0, 0, True)
    
    def check_min_profit_days(self):
        if self.MIN_PROFIT_DAYS:
            df = pd.DataFrame(self.deals)
            if not df.empty:
                df.drop(df[df["action"] == "Balance"].index, inplace=True)
                df["server_time_date"] = df["date"].apply(
                    lambda row: convert_to_mt5_server_time(
                        datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%S.%f0%z")
                    ).date(),
                )
                grouped_df = df.groupby('server_time_date')['profit'].sum().reset_index()
                grouped_df["0.5_profit"]=None
                
                for index, row in grouped_df.iterrows():
                    eod_balance, _ = self.get_eod_data(str(row["server_time_date"]))
                    if eod_balance:
                        grouped_df.at[index, '0.5_profit'] = row["profit"] >= (eod_balance*self.DAILY_PROFIT_DAY_TARGET)/100
                profit_days = grouped_df[grouped_df > 0].count()
                target_profit_days = self.MIN_PROFIT_DAYS or 0
                return (profit_days, profit_days >= target_profit_days)
        return (0, 0)

    def validate_objectives(self):
        trading_days = None
        if self.deals:
            trading_days = self.validate_trading_days()
        drawdown_result = self.validate_drawdown()
        profit_target = self.validate_profit_target()
        consistency_target, consistency_result, is_consistent = (
            self.check_consistency()
        )
        profit_days, is_min_profit_days = self.check_min_profit_days()
        context = {
            "trading_days": trading_days,
            "drawdown_result": drawdown_result,
            "profit_target": profit_target,
            "min_profit_days": {
                "target": self.MIN_PROFIT_DAYS,
                "result": profit_days,
                "status": (is_min_profit_days and self.STATUS_SUCCESS)
                or self.STATUS_INPROGRESS,
            },
            "consistency": {
                "target": consistency_target,
                "result": consistency_result,
                "status": (not is_consistent and self.STATUS_INPROGRESS)
                or self.STATUS_INPROGRESS,
            },
            "overall_status": self.STATUS_INPROGRESS,
        }
        if profit_target and trading_days:
            if (
                (
                    trading_days["status"]
                    == profit_target["status"]
                    == self.STATUS_SUCCESS
                )
                and drawdown_result["status"] != self.STATUS_FAILED
                and ((
                        self.MIN_PROFIT_DAYS
                        and context["min_profit_days"]["status"] == self.STATUS_SUCCESS
                    )
                    or (not self.MIN_PROFIT_DAYS))
                and context["consistency"]["status"] != self.STATUS_FAILED
            ):
                context["overall_status"] = self.STATUS_SUCCESS
                context["drawdown_result"]["max_loss"]["status"] = self.STATUS_SUCCESS
                context["drawdown_result"]["max_daily_loss"][
                    "status"
                ] = self.STATUS_SUCCESS
            elif drawdown_result["status"] == self.STATUS_FAILED:
                context["overall_status"] = self.STATUS_FAILED
                context["drawdown_result"]["is_disqualified"] = True

        # Update progress to Failed or Success
        if context["overall_status"] in [self.STATUS_FAILED, self.STATUS_SUCCESS]:
            if (
                context["overall_status"] == self.STATUS_SUCCESS
                and drawdown_result["account_type"] == "Funded"
            ):
                return context

            progress = context["overall_status"]
            r = (
                progress,
                drawdown_result.get("breached_at", ""),
                context["drawdown_result"]["is_disqualified"],
                True,
                str(drawdown_result.get("breached_max_daily_loss", 0)),
                float(drawdown_result.get("breached_max_loss", 0.0)),
                self.login,
            )
            db.update_record(table="public.challenge_accountmodel", data=r, where_clause="login_id = (%s)", where_params=(self.login,))
            self.close_account()

        return context


class CTraderValidation(BaseValidation):
    def __init__(self, login, validate_data):
        super().__init__(login)
        self.logger = setup_logger(f"{self.__class__.__name__}", f"logs/{self.__class__.__name__}.log", config.log_level)
        self.logger.info(f"Initialized {self.__class__.__name__} for {self.login}")

        q = 'SELECT "challenge_challengemodel"."name", "challenge_challengemodel"."plan_type", "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss", "challenge_ctraderaccount"."status", \
                "challenge_ctraderaccount"."is_consistent",\
                "challenge_challengemodel"."consistency_phase_1", \
                "challenge_challengemodel"."consistency_phase_2", \
                "challenge_challengemodel"."consistency_phase_3", \
                "challenge_challengemodel"."steps", \
                "challenge_challengemodel"."trailing_mll", \
                "challenge_challengemodel"."mininum_profit_days", \
                "challenge_ctraderaccount"."start_date"\
        FROM "challenge_ctraderaccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_ctraderaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_ctraderaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        (
            self.challenge_name,
            self.challenge_plan_type,
            self.ACCOUNT_SIZE,
            self.MAXLOSS,
            self.MAXDAILYLOSS,
            self.status,
            self.is_consistent,
            self.consistency_phase_1,
            self.consistency_phase_2,
            self.consistency_phase_3,
            self.STEPS,
            self.TRAILING_MLL,
            self.MIN_PROFIT_DAYS,
            self.start_date,
        ) = data
        self.ACCOUNT_SIZE = int(self.ACCOUNT_SIZE)
        self.MAXDAILYLOSS = int(self.MAXDAILYLOSS)
        self.MAXLOSS = int(self.MAXLOSS)
        self.DAILY_PROFIT_DAY_TARGET = 0.5
        self.validate_data = validate_data
        try:
            self.deals = ctrader_client.get_deals(self.login)
        except:
            self.deals = []

    def close_account(self):
        ctrader_client.close_orders_and_positions(self.login)
        ctrader_client.read_only_state(self.login)
        backend_client.close_account(self.login, platform="ctrader")

    def get_eod_data(self, date):
        date_dt = datetime.datetime.strptime(date, "%Y-%m-%d")
        dt_yesterday_dt = (date_dt - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        eod_balance = eod_equity = None
        dt_yesterday_date = str(dt_yesterday_dt.date())
        cache_key = f"ctrader:eod_data:{self.login}:{str(dt_yesterday_date)}"
        eod_data = redis_client.get(cache_key)

        if eod_data:
            eod_data = pickle.loads(eod_data)
            eod_balance = eod_data["balance"]
            eod_equity = eod_data["equity"]
        else:
            q = 'SELECT "challenge_ctradereodreport"."balance", "challenge_ctradereodreport"."equity" FROM "challenge_ctradereodreport" WHERE ("challenge_ctradereodreport"."login_id" = (%s) AND ("challenge_ctradereodreport"."time" AT TIME ZONE \'UTC\')::date = (%s))'
            data = db.fetch_one(q, (self.login, dt_yesterday_date))
            if data:
                eod_balance = float(data[0])
                eod_equity = float(data[1])
            else:
                q = 'SELECT "challenge_balanceequity"."balance", "challenge_balanceequity"."equity" FROM \
                    "challenge_balanceequity" WHERE ("challenge_balanceequity"."login_id" = (%s) \
                    AND "challenge_balanceequity"."time" <= (%s)) ORDER BY "challenge_balanceequity"."time" DESC LIMIT 1'
                data = db.fetch_one(q, (self.login, convert_to_mt5_server_time(dt_yesterday_dt)))
                if data:
                    eod_balance = float(data[0])
                    eod_equity = float(data[1])
                else:
                    eod_balance = float(self.ACCOUNT_SIZE)
                    eod_equity = float(self.ACCOUNT_SIZE)
            try:
                redis_client.setex(
                    key=cache_key,
                    value=pickle.dumps({"balance": eod_balance, "equity": eod_equity}),
                    ex=REDIS_TTL,
                )
            except:
                pass
        return (eod_balance, eod_equity)
    
    
    def validate_drawdowns(self):
        q = 'SELECT "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss",  \
            "challenge_ctraderaccount"."status" FROM "challenge_ctraderaccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_ctraderaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_ctraderaccount"."login_id" = (%s)'

        data = db.fetch_one(q, (self.login,))

        ACCOUNT_SIZE = int(data[0])
        ACCOUNT_TYPE = data[3]
        MINI_DRAWDOWN_CAP = ACCOUNT_SIZE - int(data[1])
        MIN_MLL_CAP = 0
        MLL_CONSTANT_VALUE = (self.ACCOUNT_SIZE * self.TRAILING_MLL)/100
        MLL_MAX_BALANCE_THRESHOLD = ACCOUNT_SIZE + (
        (ACCOUNT_SIZE * self.TRAILING_MLL) / 100
        )

        min_daily_loss_cap = ((ACCOUNT_SIZE - int(data[2])) / ACCOUNT_SIZE) * 100

        validate_balance = self.validate_data["balance"]
        validate_equity = self.validate_data["equity"]
        validate_time = convert_to_mt5_server_time(self.validate_data["utc_time"])
        validate_id = self.validate_data["id"]
        q = '''
            With cummax_cte as (
                SELECT 
                    id,
                    LEAST(MAX(LEAST(balance, (%s))) OVER (PARTITION BY login_id ORDER BY time), (%s)) AS cummax_clipped
                FROM 
                    challenge_balanceequity
                WHERE 
                    login_id = (%s)
                ORDER BY time
            )
            SELECT cummax_clipped FROM cummax_cte WHERE id = (%s)
            '''
        highest_trailing_balance = db.fetch_one(q, (MLL_MAX_BALANCE_THRESHOLD, MLL_MAX_BALANCE_THRESHOLD, self.login, validate_id))[0]

        dt_yesterday_dt = (validate_time - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        dt_yesterday_date = str(dt_yesterday_dt.date())
        eod_balance, eod_equity = self.get_eod_data(str(validate_time.date()))
        if self.STEPS in [1,3] or (self.challenge_plan_type == "Alpha pro" and "6%" in self.challenge_name):
            if eod_equity > eod_balance:
                eod_balance = eod_equity

        # Drawdown initializations
        breached_at = ""
        context = {
            "is_disqualified": False,
            "breached_max_daily_loss": "",
            "breached_max_loss": 0.0,
            "breached_at": "",
            "status": self.STATUS_INPROGRESS,
            "account_type": ACCOUNT_TYPE,
            "max_daily_loss": {
                "result": 0,
                "target": 0,
                "remaining": int(data[2]),
                "status": self.STATUS_INPROGRESS,
            },
            "max_loss": {
                "result": 0,
                "target": int(data[1]),
                "status": self.STATUS_INPROGRESS,
            },
            "mll": {
                "result": 0,
                "remaining": 0,
                "target": 0,
                "target_percent": self.TRAILING_MLL,
                "status": self.STATUS_INPROGRESS,
            },
        }
        if self.TRAILING_MLL:
            MIN_MLL_CAP = (
                highest_trailing_balance - MLL_CONSTANT_VALUE
            ) / 100
            context["mll"] = {
                "result": 0 if highest_trailing_balance - validate_equity < 0 else highest_trailing_balance - validate_equity,
                "remaining": validate_equity - MIN_MLL_CAP
                / 100,
                "target": (MIN_MLL_CAP and (highest_trailing_balance - MIN_MLL_CAP) or 0),
                "status": self.STATUS_INPROGRESS,
            }
            context["mll"]["threshold"] = MIN_MLL_CAP

            if MIN_MLL_CAP and (validate_equity < MIN_MLL_CAP or validate_balance < MIN_MLL_CAP):
                if validate_equity < MIN_MLL_CAP:
                    context["mll"]["result"] = highest_trailing_balance - validate_equity
                else:
                    context["mll"]["result"] = highest_trailing_balance - validate_balance
                context["mll"]["status"] = self.STATUS_FAILED
                self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
                breached_at = json.dumps(self.validate_data)

                context["is_disqualified"] = True

        MIN_DD_CAP = (eod_balance * min_daily_loss_cap) / 100
        context["max_daily_loss"]["target"] = eod_balance - MIN_DD_CAP

        context["max_daily_loss"]["result"] = eod_balance - validate_equity
        context["max_daily_loss"]["remaining"] = validate_equity - MIN_DD_CAP

        # Max loss validation
        context["max_loss"]["result"] = (
            0 if ACCOUNT_SIZE - validate_equity < 0 else ACCOUNT_SIZE - validate_equity
        )
        if validate_equity < MINI_DRAWDOWN_CAP or validate_balance < MINI_DRAWDOWN_CAP:
            if validate_equity < MINI_DRAWDOWN_CAP:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_equity
            else:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_balance
            context["max_loss"]["status"] = self.STATUS_FAILED
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_loss"] = context["max_loss"]["result"]
            context["is_disqualified"] = True

        # Max daily loss validation
        if validate_equity < MIN_DD_CAP:
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_daily_loss"] = context["max_daily_loss"]["result"]
            context["max_daily_loss"]["status"] = self.STATUS_FAILED
            context["max_daily_loss"]["remaining"] = 0
            context["is_disqualified"] = True
            context["max_loss"]["result"] = (
                0
                if ACCOUNT_SIZE - validate_equity < 0
                else ACCOUNT_SIZE - validate_equity
            )
            context["breached_max_loss"] = context["max_loss"]["result"]

        if context["is_disqualified"]:
            context["status"] = self.STATUS_FAILED
            context["breached_at"] = breached_at

        return context

    def validate_profit_target(self):
        q = 'SELECT "challenge_ctraderaccount"."status", "challenge_challengemodel"."Evaluation_Phase_1", \
            "challenge_challengemodel"."Evaluation_Phase_2", "challenge_challengemodel"."account_balance" FROM "challenge_ctraderaccount" LEFT OUTER JOIN \
            "challenge_challengemodel" ON ("challenge_ctraderaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_ctraderaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))

        status = data[0]
        eval1 = data[1]
        eval2 = data[2]
        account_size = int(data[3])

        equity = self.validate_data["equity"]
        target = math.inf
        if status == "Evaluation":
            target = int(eval1)
        elif status in ["Verification", "Verification 2"]:
            target = int(eval2)
        elif status == "Funded":
            target = math.inf

        pnl = equity - account_size
        context = {"status": self.STATUS_INPROGRESS, "phase": status, "result": pnl}
        if pnl >= target:
            context["status"] = self.STATUS_SUCCESS
        return context

    def validate_trading_days(self):
        days = set()
        deals = self.deals
        if deals:
            for deal in deals:
                if deal["trade_side"] in ["Buy", "Sell"]:
                    deal_date = str(
                        convert_to_mt5_server_time(
                            datetime.datetime.strptime(
                                deal["date"], ("." in deal["date"] and "%Y-%m-%d %H:%M:%S.%f") or "%Y-%m-%d %H:%M:%S"
                            )
                        ).date()
                    )
                    days.add(deal_date)
        q = 'SELECT "challenge_challengemodel"."minimum_trading_days" FROM "challenge_ctraderaccount" \
            LEFT OUTER JOIN "challenge_challengemodel" ON ("challenge_ctraderaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_ctraderaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        minimum_trading_days = data[0]

        context = {
            "status": self.STATUS_INPROGRESS,
            "result": len(days),
            "target": minimum_trading_days,
        }

        if len(days) >= minimum_trading_days:
            context["status"] = self.STATUS_SUCCESS
        return context
    
    def consistency(self):

        if not self.is_consistent:
            return None
        
        else:
            if self.STEPS == 1:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.FUNDED:
                    return self.consistency_phase_2
            elif self.STEPS == 2:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
            elif self.STEPS == 3:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.VERIFICATION2_PHASE:
                    return self.consistency_phase_3
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
        return None

    def check_consistency(self):
        if self.consistency():
            consistency_threshold = self.consistency()
            highest_profit = 0
            total_profit = 0
            trade_history = self.deals
            if not trade_history:
                return (0, 0, True)
            df = pd.DataFrame(trade_history)
            df["server_time_date"] = df["date"].apply(
                lambda row: convert_to_mt5_server_time(
                    datetime.datetime.strptime(row, ("." in row and "%Y-%m-%d %H:%M:%S.%f") or "%Y-%m-%d %H:%M:%S")
                ).date(),
            )
            total_profit = df["profit"].sum()
            grouped_df = df.groupby("server_time_date")["profit"].sum().reset_index()
            grouped_df = grouped_df[grouped_df["profit"]>=0]
            total_profit = grouped_df["profit"].sum()
            highest_profit = grouped_df["profit"].max()
            if grouped_df.empty:
                highest_profit = 0
            consistency = (total_profit and (highest_profit / total_profit) * 100) or 0
            return (
                consistency_threshold,
                consistency,
                consistency <= consistency_threshold,
            )
        return (0, 0, True)
    
    def check_min_profit_days(self):
        if self.MIN_PROFIT_DAYS:
            df = pd.DataFrame(self.deals)
            target_profit_days = self.MIN_PROFIT_DAYS or 0
            if not df.empty:
                df["server_time_date"] = df["date"].apply(
                    lambda row: convert_to_mt5_server_time(
                        datetime.datetime.strptime(row, ("." in row and "%Y-%m-%d %H:%M:%S.%f") or "%Y-%m-%d %H:%M:%S")
                    ).date(),
                )
                grouped_df = df.groupby('server_time_date')['profit'].sum().reset_index()
                grouped_df["0.5_profit"]=None
                for index, row in grouped_df.iterrows():
                        eod_balance, _ = self.get_eod_data(str(row["server_time_date"]))
                        if eod_balance:
                            grouped_df.at[index, '0.5_profit'] = row["profit"] >= (eod_balance*self.DAILY_PROFIT_DAY_TARGET)/100
                profit_days = grouped_df['0.5_profit'].sum() or 0
                return (profit_days, profit_days >= target_profit_days)
        return (0, 0)

    def validate_objectives(self):
        try:
            trading_days = 0
            trading_days = self.validate_trading_days()
            drawdown_result = self.validate_drawdowns()
            profit_target = self.validate_profit_target()
            consistency_target, consistency_result, is_consistent = (
                self.check_consistency()
            )
            profit_days, is_min_profit_days = self.check_min_profit_days()
            context = {
                "trading_days": trading_days,
                "drawdown_result": drawdown_result,
                "profit_target": profit_target,
                "martingale": None,
                "min_profit_days": {
                    "target": self.MIN_PROFIT_DAYS,
                    "result": profit_days,
                    "status": (is_min_profit_days and self.STATUS_SUCCESS)
                    or self.STATUS_INPROGRESS,
                },
                "consistency": {
                    "target": consistency_target,
                    "result": consistency_result,
                    "status": (not is_consistent and self.STATUS_INPROGRESS)
                    or self.STATUS_INPROGRESS,
                },
                "overall_status": self.STATUS_INPROGRESS,
            }
            if profit_target and trading_days:
                if (
                    (
                        trading_days["status"]
                        == profit_target["status"]
                        == self.STATUS_SUCCESS
                    )
                    and drawdown_result["status"] != self.STATUS_FAILED
                    and ((
                            self.MIN_PROFIT_DAYS
                            and context["min_profit_days"]["status"] == self.STATUS_SUCCESS
                        )
                        or (not self.MIN_PROFIT_DAYS))
                    and context["consistency"]["status"] != self.STATUS_FAILED
                ):
                    context["overall_status"] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_daily_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                elif drawdown_result["status"] == self.STATUS_FAILED:
                    context["overall_status"] = self.STATUS_FAILED
                    context["drawdown_result"]["is_disqualified"] = True

            # Update progress to Failed or Success
            if context["overall_status"] in [self.STATUS_FAILED, self.STATUS_SUCCESS]:
                if (
                    context["overall_status"] == self.STATUS_SUCCESS
                    and drawdown_result["account_type"] == "Funded"
                ):
                    return context

                progress = context["overall_status"]
                r = (
                    progress,
                    drawdown_result.get("breached_at", ""),
                    context["drawdown_result"]["is_disqualified"],
                    True,
                    str(drawdown_result.get("breached_max_daily_loss", 0)),
                    float(drawdown_result.get("breached_max_loss", 0.0)),
                    self.login,
                )
                db.update_record(table="public.challenge_ctraderaccount", data=r, where_clause="login_id = (%s)", where_params=(self.login,))
                self.close_account()
        except Exception as e:
            self.logger.error(f"Error in validate_objectives: {str(e)}")


class DXTradeValidation(BaseValidation):
    def __init__(self, login, validate_data):
        super().__init__(login)
        self.logger = setup_logger(f"{self.__class__.__name__}", f"logs/{self.__class__.__name__}.log", config.log_level)
        self.logger.info(f"Initialized {self.__class__.__name__} for {self.login}")
        q = 'SELECT "challenge_challengemodel"."name", "challenge_challengemodel"."plan_type", "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss", "challenge_dxtradeaccount"."status", \
                "challenge_dxtradeaccount"."is_consistent",\
                "challenge_challengemodel"."consistency_phase_1", \
                "challenge_challengemodel"."consistency_phase_2", \
                "challenge_challengemodel"."consistency_phase_3", \
                "challenge_challengemodel"."steps", \
                "challenge_challengemodel"."trailing_mll", \
                "challenge_challengemodel"."mininum_profit_days", \
                "challenge_dxtradeaccount"."start_date"\
        FROM "challenge_dxtradeaccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_dxtradeaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_dxtradeaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        (
            self.challenge_name,
            self.challenge_plan_type,
            self.ACCOUNT_SIZE,
            self.MAXLOSS,
            self.MAXDAILYLOSS,
            self.status,
            self.is_consistent,
            self.consistency_phase_1,
            self.consistency_phase_2,
            self.consistency_phase_3,
            self.STEPS,
            self.TRAILING_MLL,
            self.MIN_PROFIT_DAYS,
            self.start_date,
        ) = data
        self.ACCOUNT_SIZE = int(self.ACCOUNT_SIZE)
        self.MAXDAILYLOSS = int(self.MAXDAILYLOSS)
        self.MAXLOSS = int(self.MAXLOSS)
        self.DAILY_PROFIT_DAY_TARGET = 0.5
        self.validate_data = validate_data
        try:
            self.deals = dxtrade_client.get_deals(self.login)
        except:
            self.deals = []

    def close_account(self):
        dxtrade_client.close_orders_and_positions(self.login)
        dxtrade_client.read_only_state(self.login)
        backend_client.close_account(self.login, platform="dxtrade")

    
    def get_eod_data(self, date):
        date_dt = datetime.datetime.strptime(date, "%Y-%m-%d")
        dt_yesterday_dt = (date_dt - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        eod_balance = eod_equity = None
        dt_yesterday_date = str(dt_yesterday_dt.date())
        cache_key = f"dxtrade:eod_data:{self.login}:{str(dt_yesterday_date)}"
        eod_data = redis_client.get(cache_key)

        if eod_data:
            eod_data = pickle.loads(eod_data)
            eod_balance = eod_data["balance"]
            eod_equity = eod_data["equity"]
        else:
            q = 'SELECT "challenge_dxtradeeodreport"."balance", "challenge_dxtradeeodreport"."equity" FROM "challenge_dxtradeeodreport" WHERE ("challenge_dxtradeeodreport"."login_id" = (%s) AND ("challenge_dxtradeeodreport"."time" AT TIME ZONE \'UTC\')::date = (%s))'
            data = db.fetch_one(q, (self.login, dt_yesterday_date))
            if data:
                eod_balance = float(data[0])
                eod_equity = float(data[1])
            else:
                q = 'SELECT "challenge_dxtradebalanceequity"."balance", "challenge_dxtradebalanceequity"."equity" FROM \
                    "challenge_dxtradebalanceequity" WHERE ("challenge_dxtradebalanceequity"."login_id" = (%s) \
                    AND "challenge_dxtradebalanceequity"."time" <= (%s)) ORDER BY "challenge_dxtradebalanceequity"."time" DESC LIMIT 1'
                data = db.fetch_one(q, (self.login, convert_to_mt5_server_time(dt_yesterday_dt)))
                if data:
                    eod_balance = float(data[0])
                    eod_equity = float(data[1])
                else:
                    eod_balance = float(self.ACCOUNT_SIZE)
                    eod_equity = float(self.ACCOUNT_SIZE)
            try:
                redis_client.setex(
                    key=cache_key,
                    value=pickle.dumps({"balance": eod_balance, "equity": eod_equity}),
                    ex=REDIS_TTL,
                )
            except:
                pass
        return (eod_balance, eod_equity)
    
    def validate_drawdowns(self):
        q = 'SELECT "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss",  \
            "challenge_dxtradeaccount"."status" FROM "challenge_dxtradeaccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_dxtradeaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_dxtradeaccount"."login_id" = (%s)'

        data = db.fetch_one(q, (self.login,))

        ACCOUNT_SIZE = int(data[0])
        ACCOUNT_TYPE = data[3]
        MINI_DRAWDOWN_CAP = ACCOUNT_SIZE - int(data[1])
        MIN_MLL_CAP = 0
        MLL_CONSTANT_VALUE = (self.ACCOUNT_SIZE * self.TRAILING_MLL)/100
        MLL_MAX_BALANCE_THRESHOLD = ACCOUNT_SIZE + (
        (ACCOUNT_SIZE * self.TRAILING_MLL) / 100
        )

        min_daily_loss_cap = ((ACCOUNT_SIZE - int(data[2])) / ACCOUNT_SIZE) * 100

        validate_balance = self.validate_data["balance"]
        validate_equity = self.validate_data["equity"]
        validate_time = convert_to_mt5_server_time(self.validate_data["utc_time"])
        validate_id = self.validate_data["id"]
        q = '''
            With cummax_cte as (
                SELECT 
                    id,
                    LEAST(MAX(LEAST(balance, (%s))) OVER (PARTITION BY login_id ORDER BY time), (%s)) AS cummax_clipped
                FROM 
                    challenge_dxtradebalanceequity
                WHERE 
                    login_id = (%s)
                ORDER BY time
            )
            SELECT cummax_clipped FROM cummax_cte WHERE id= (%s)
            '''
        highest_trailing_balance = db.fetch_one(q, (MLL_MAX_BALANCE_THRESHOLD, MLL_MAX_BALANCE_THRESHOLD, self.login, validate_id))[0]

        dt_yesterday_dt = (validate_time - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        dt_yesterday_date = str(dt_yesterday_dt.date())
        eod_balance, eod_equity = self.get_eod_data(str(validate_time.date()))
        if self.STEPS in [1,3] or (self.challenge_plan_type == "Alpha pro" and "6%" in self.challenge_name):
            if eod_equity > eod_balance:
                eod_balance = eod_equity

        # Drawdown initializations
        breached_at = ""
        context = {
            "is_disqualified": False,
            "breached_max_daily_loss": "",
            "breached_max_loss": 0.0,
            "breached_at": "",
            "status": self.STATUS_INPROGRESS,
            "account_type": ACCOUNT_TYPE,
            "max_daily_loss": {
                "result": 0,
                "target": 0,
                "remaining": int(data[2]),
                "status": self.STATUS_INPROGRESS,
            },
            "max_loss": {
                "result": 0,
                "target": int(data[1]),
                "status": self.STATUS_INPROGRESS,
            },
            "mll": {
                "result": 0,
                "remaining": 0,
                "target": 0,
                "target_percent": self.TRAILING_MLL,
                "status": self.STATUS_INPROGRESS,
            },
        }
        if self.TRAILING_MLL:
            MIN_MLL_CAP = (
                highest_trailing_balance - MLL_CONSTANT_VALUE
            ) / 100
            context["mll"] = {
                "result": 0 if highest_trailing_balance - validate_equity < 0 else highest_trailing_balance - validate_equity,
                "remaining": validate_equity - MIN_MLL_CAP
                / 100,
                "target": (MIN_MLL_CAP and (highest_trailing_balance - MIN_MLL_CAP) or 0),
                "status": self.STATUS_INPROGRESS,
            }
            context["mll"]["threshold"] = MIN_MLL_CAP

            if MIN_MLL_CAP and (validate_equity < MIN_MLL_CAP or validate_balance < MIN_MLL_CAP):
                if validate_equity < MIN_MLL_CAP:
                    context["mll"]["result"] = highest_trailing_balance - validate_equity
                else:
                    context["mll"]["result"] = highest_trailing_balance - validate_balance
                context["mll"]["status"] = self.STATUS_FAILED
                self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
                breached_at = json.dumps(self.validate_data)

                context["is_disqualified"] = True

        MIN_DD_CAP = (eod_balance * min_daily_loss_cap) / 100
        context["max_daily_loss"]["target"] = eod_balance - MIN_DD_CAP

        context["max_daily_loss"]["result"] = eod_balance - validate_equity
        context["max_daily_loss"]["remaining"] = validate_equity - MIN_DD_CAP

        # Max loss validation
        context["max_loss"]["result"] = (
            0 if ACCOUNT_SIZE - validate_equity < 0 else ACCOUNT_SIZE - validate_equity
        )
        if validate_equity < MINI_DRAWDOWN_CAP or validate_balance < MINI_DRAWDOWN_CAP:
            if validate_equity < MINI_DRAWDOWN_CAP:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_equity
            else:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_balance
            context["max_loss"]["status"] = self.STATUS_FAILED
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_loss"] = context["max_loss"]["result"]
            context["is_disqualified"] = True

        # Max daily loss validation
        if validate_equity < MIN_DD_CAP:
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_daily_loss"] = context["max_daily_loss"]["result"]
            context["max_daily_loss"]["status"] = self.STATUS_FAILED
            context["max_daily_loss"]["remaining"] = 0
            context["is_disqualified"] = True
            context["max_loss"]["result"] = (
                0
                if ACCOUNT_SIZE - validate_equity < 0
                else ACCOUNT_SIZE - validate_equity
            )
            context["breached_max_loss"] = context["max_loss"]["result"]

        if context["is_disqualified"]:
            context["status"] = self.STATUS_FAILED
            context["breached_at"] = breached_at

        return context


    def validate_profit_target(self):
        q = 'SELECT "challenge_dxtradeaccount"."status", "challenge_challengemodel"."Evaluation_Phase_1", \
            "challenge_challengemodel"."Evaluation_Phase_2", "challenge_challengemodel"."account_balance" FROM "challenge_dxtradeaccount" LEFT OUTER JOIN \
            "challenge_challengemodel" ON ("challenge_dxtradeaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_dxtradeaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))

        status = data[0]
        eval1 = data[1]
        eval2 = data[2]
        account_size = int(data[3])

        equity = self.validate_data["equity"]
        target = math.inf
        if status == "Evaluation":
            target = int(eval1)
        elif status in ["Verification", "Verification 2"]:
            target = int(eval2)
        elif status == "Funded":
            target = math.inf

        pnl = equity - account_size
        context = {"status": self.STATUS_INPROGRESS, "phase": status, "result": pnl}
        if pnl >= target:
            context["status"] = self.STATUS_SUCCESS
        return context

    def validate_trading_days(self):
        days = set()
        deals = self.deals
        for deal in deals:
            if deal["action"] in ["BUY", "SELL"]:
                open_date = str(
                    convert_to_mt5_server_time(
                        datetime.datetime.strptime(
                            deal["date"], ("." in deal["date"] and "%Y-%m-%dT%H:%M:%S.%fZ") or "%Y-%m-%dT%H:%M:%SZ"
                        )
                    ).date()
                )
                days.add(open_date)
        q = 'SELECT "challenge_challengemodel"."minimum_trading_days" FROM "challenge_dxtradeaccount" \
            LEFT OUTER JOIN "challenge_challengemodel" ON ("challenge_dxtradeaccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_dxtradeaccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        minimum_trading_days = data[0]

        context = {
            "status": self.STATUS_INPROGRESS,
            "result": len(days),
            "target": minimum_trading_days,
        }

        if len(days) >= minimum_trading_days:
            context["status"] = self.STATUS_SUCCESS
        return context
    
    def consistency(self):
        start_date = datetime.datetime(2025, 1, 28, 11, 0, 0, 0, pytz.UTC)

        if not self.is_consistent:
            return None
        
        else:
            if self.STEPS == 1:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.FUNDED:
                    return self.consistency_phase_2
            elif self.STEPS == 2:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
            elif self.STEPS == 3:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.VERIFICATION2_PHASE:
                    return self.consistency_phase_3
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
        return None

    def check_consistency(self):
        if self.consistency():
            consistency_threshold = self.consistency()
            highest_profit = 0
            total_profit = 0
            trade_history = self.deals
            if not trade_history:
                return (0, 0, True)
            df = pd.DataFrame(trade_history)
            total_profit = df["profit"].sum()
            df["server_time_date"] = df["date"].apply(
                lambda row: convert_to_mt5_server_time(
                    datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%S.%fZ")
                    if "." in row
                    else datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%SZ")
                ).date(),
            )
            grouped_df = df.groupby("server_time_date")["profit"].sum().reset_index()
            grouped_df = grouped_df[grouped_df["profit"]>=0]
            total_profit = grouped_df["profit"].sum()
            highest_profit = grouped_df["profit"].max()
            if grouped_df.empty:
                highest_profit = 0
            consistency = (total_profit and (highest_profit / total_profit) * 100) or 0

            return (
                consistency_threshold,
                consistency,
                consistency <= consistency_threshold,
            )
        return (0, 0, True)
    

    def check_min_profit_days(self):
        if self.MIN_PROFIT_DAYS:
            df = pd.DataFrame(self.deals)
            target_profit_days = self.MIN_PROFIT_DAYS or 0
            if not df.empty:
                df["server_time_date"] = df["date"].apply(
                    lambda row: convert_to_mt5_server_time(
                        datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%S.%fZ")
                        if "." in row
                        else datetime.datetime.strptime(row, "%Y-%m-%dT%H:%M:%SZ")
                    ).date(),
                )
                grouped_df = df.groupby("server_time_date")["profit"].sum().reset_index()
                grouped_df["0.5_profit"] = None
                for index, row in grouped_df.iterrows():
                    eod_balance, _ = self.get_eod_data(str(row["server_time_date"]))
                    if eod_balance:
                        grouped_df.at[index, "0.5_profit"] = (
                            row["profit"]
                            >= (eod_balance * self.DAILY_PROFIT_DAY_TARGET) / 100
                        )
                profit_days = grouped_df["0.5_profit"].sum() or 0
                return (profit_days, profit_days >= target_profit_days)
        return (0, 0)


    def validate_objectives(self):
        try:
            trading_days = 0
            trading_days = self.validate_trading_days()
            drawdown_result = self.validate_drawdowns()
            profit_target = self.validate_profit_target()
            consistency_target, consistency_result, is_consistent = (
                self.check_consistency()
            )
            profit_days, is_min_profit_days = self.check_min_profit_days()
            context = {
                "trading_days": trading_days,
                "drawdown_result": drawdown_result,
                "profit_target": profit_target,
                "martingale": None,
                "min_profit_days": {
                    "target": self.MIN_PROFIT_DAYS,
                    "result": profit_days,
                    "status": (is_min_profit_days and self.STATUS_SUCCESS)
                    or self.STATUS_INPROGRESS,
                },
                "consistency": {
                    "target": consistency_target,
                    "result": consistency_result,
                    "status": (not is_consistent and self.STATUS_INPROGRESS)
                    or self.STATUS_INPROGRESS,
                },
                "overall_status": self.STATUS_INPROGRESS,
            }
            if profit_target and trading_days:
                if (
                    (
                        trading_days["status"]
                        == profit_target["status"]
                        == self.STATUS_SUCCESS
                    )
                    and drawdown_result["status"] != self.STATUS_FAILED
                    and ((
                            self.MIN_PROFIT_DAYS
                            and context["min_profit_days"]["status"] == self.STATUS_SUCCESS
                        )
                        or (not self.MIN_PROFIT_DAYS))
                    and context["consistency"]["status"] != self.STATUS_FAILED
                ):
                    context["overall_status"] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_daily_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                elif drawdown_result["status"] == self.STATUS_FAILED:
                    context["overall_status"] = self.STATUS_FAILED
                    context["drawdown_result"]["is_disqualified"] = True

            # Update progress to Failed or Success
            if context["overall_status"] in [self.STATUS_FAILED, self.STATUS_SUCCESS]:
                if (
                    context["overall_status"] == self.STATUS_SUCCESS
                    and drawdown_result["account_type"] == "Funded"
                ):
                    return context

                progress = context["overall_status"]
                r = (
                    progress,
                    drawdown_result.get("breached_at", ""),
                    context["drawdown_result"]["is_disqualified"],
                    True,
                    str(drawdown_result.get("breached_max_daily_loss", 0)),
                    float(drawdown_result.get("breached_max_loss", 0.0)),
                    self.login,
                )
                db.update_record(table="public.challenge_dxtradeaccount", data=r, where_clause="login_id = (%s)", where_params=(self.login,))
                self.close_account()

            return context
        except Exception as e:
            self.logger.error(f"Error in validate_objectives: {str(e)}")


class TradelockerValidation(BaseValidation):
    def __init__(self, login, validate_data):
        super().__init__(login, validate_data)
        self.logger = setup_logger(f"{self.__class__.__name__}", f"logs/{self.__class__.__name__}.log", config.log_level)
        self.logger.info(f"Initialized {self.__class__.__name__} for {self.login}")
        q = 'SELECT "challenge_challengemodel"."name", "challenge_challengemodel"."plan_type", "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss", "challenge_tradelockeraccount"."status", \
                "challenge_tradelockeraccount"."is_consistent",\
                "challenge_challengemodel"."consistency_phase_1", \
                "challenge_challengemodel"."consistency_phase_2", \
                "challenge_challengemodel"."consistency_phase_3", \
                "challenge_challengemodel"."steps", \
                "challenge_challengemodel"."trailing_mll", \
                "challenge_challengemodel"."mininum_profit_days", \
                "challenge_tradelockeraccount"."start_date"\
        FROM "challenge_tradelockeraccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_tradelockeraccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_tradelockeraccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        (
            self.challenge_name,
            self.challenge_plan_type,
            self.ACCOUNT_SIZE,
            self.MAXLOSS,
            self.MAXDAILYLOSS,
            self.status,
            self.is_consistent,
            self.consistency_phase_1,
            self.consistency_phase_2,
            self.consistency_phase_3,
            self.STEPS,
            self.TRAILING_MLL,
            self.MIN_PROFIT_DAYS,
            self.start_date,
        ) = data
        self.ACCOUNT_SIZE = int(self.ACCOUNT_SIZE)
        self.MAXDAILYLOSS = int(self.MAXDAILYLOSS)
        self.MAXLOSS = int(self.MAXLOSS)
        self.DAILY_PROFIT_DAY_TARGET = 0.5
        try:
            self.deals = tradelocker_client.get_deals(self.login)
        except:
            self.deals = []
        self.validate_data = validate_data

    def close_account(self):
        tradelocker_client.close_orders_and_positions(self.login)
        tradelocker_client.read_only_state(self.login)
        backend_client.close_account(self.login, platform="tradelocker")
    
    def get_eod_data(self, date):
        date_dt = datetime.datetime.strptime(date, "%Y-%m-%d")
        dt_yesterday_dt = (date_dt - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        eod_balance = eod_equity = None
        dt_yesterday_date = str(dt_yesterday_dt.date())
        cache_key = f"tradelocker:eod_data:{self.login}:{str(dt_yesterday_date)}"
        eod_data = redis_client.get(cache_key)

        if eod_data:
            eod_data = pickle.loads(eod_data)
            eod_balance = eod_data["balance"]
            eod_equity = eod_data["equity"]
        else:
            q = 'SELECT "challenge_tradelockereodreport"."balance", "challenge_tradelockereodreport"."equity" FROM "challenge_tradelockereodreport" WHERE ("challenge_tradelockereodreport"."login_id" = (%s) AND ("challenge_tradelockereodreport"."time" AT TIME ZONE \'UTC\')::date = (%s))'
            data = db.fetch_one(q, (self.login, dt_yesterday_date))
            if data:
                eod_balance = float(data[0])
                eod_equity = float(data[1])
            else:
                q = 'SELECT "challenge_tradelockerbalanceequity"."balance", "challenge_tradelockerbalanceequity"."equity" FROM \
                    "challenge_tradelockerbalanceequity" WHERE ("challenge_tradelockerbalanceequity"."login_id" = (%s) \
                    AND "challenge_tradelockerbalanceequity"."time" <= (%s)) ORDER BY "challenge_tradelockerbalanceequity"."time" DESC LIMIT 1'
                data = db.fetch_one(q, (self.login, convert_to_mt5_server_time(dt_yesterday_dt)))
                if data:
                    eod_balance = float(data[0])
                    eod_equity = float(data[1])
                else:
                    eod_balance = float(self.ACCOUNT_SIZE)
                    eod_equity = float(self.ACCOUNT_SIZE)
            try:
                redis_client.setex(
                    key=cache_key,
                    value=pickle.dumps({"balance": eod_balance, "equity": eod_equity}),
                    ex=REDIS_TTL,
                )
            except:
                pass
        return (eod_balance, eod_equity)
    
    def validate_drawdowns(self):
        q = 'SELECT "challenge_challengemodel"."account_balance", "challenge_challengemodel"."Max_Loss", \
            "challenge_challengemodel"."Max_Daily_Loss",  \
            "challenge_tradelockeraccount"."status" FROM "challenge_tradelockeraccount" LEFT OUTER JOIN "challenge_challengemodel" ON \
            ("challenge_tradelockeraccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_tradelockeraccount"."login_id" = (%s)'

        data = db.fetch_one(q, (self.login,))

        ACCOUNT_SIZE = int(data[0])
        ACCOUNT_TYPE = data[3]
        MINI_DRAWDOWN_CAP = ACCOUNT_SIZE - int(data[1])
        MIN_MLL_CAP = 0
        MLL_CONSTANT_VALUE = (self.ACCOUNT_SIZE * self.TRAILING_MLL)/100
        MLL_MAX_BALANCE_THRESHOLD = ACCOUNT_SIZE + (
        (ACCOUNT_SIZE * self.TRAILING_MLL) / 100
        )

        min_daily_loss_cap = ((ACCOUNT_SIZE - int(data[2])) / ACCOUNT_SIZE) * 100

        validate_balance = self.validate_data["balance"]
        validate_equity = self.validate_data["equity"]
        validate_time = convert_to_mt5_server_time(self.validate_data["utc_time"])
        validate_id = self.validate_data["id"]
        q = '''
            With cummax_cte as (
                SELECT 
                    id,
                    LEAST(MAX(LEAST(balance, (%s))) OVER (PARTITION BY login_id ORDER BY time), (%s)) AS cummax_clipped
                FROM 
                    challenge_tradelockerbalanceequity
                WHERE 
                    login_id = (%s)
                ORDER BY time
            )
            SELECT cummax_clipped FROM cummax_cte WHERE id = (%s)
            '''
        highest_trailing_balance = db.fetch_one(q, (MLL_MAX_BALANCE_THRESHOLD, MLL_MAX_BALANCE_THRESHOLD, self.login, validate_id))[0]

        dt_yesterday_dt = (validate_time - timedelta(days=1)).replace(
            hour=23, minute=59, second=59
        )
        dt_yesterday_date = str(dt_yesterday_dt.date())
        eod_balance, eod_equity = self.get_eod_data(str(validate_time.date()))
        if self.STEPS in [1,3] or (self.challenge_plan_type == "Alpha pro" and "6%" in self.challenge_name):
            if eod_equity > eod_balance:
                eod_balance = eod_equity

        # Drawdown initializations
        breached_at = ""
        context = {
            "is_disqualified": False,
            "breached_max_daily_loss": "",
            "breached_max_loss": 0.0,
            "breached_at": "",
            "status": self.STATUS_INPROGRESS,
            "account_type": ACCOUNT_TYPE,
            "max_daily_loss": {
                "result": 0,
                "target": 0,
                "remaining": int(data[2]),
                "status": self.STATUS_INPROGRESS,
            },
            "max_loss": {
                "result": 0,
                "target": int(data[1]),
                "status": self.STATUS_INPROGRESS,
            },
            "mll": {
                "result": 0,
                "remaining": 0,
                "target": 0,
                "target_percent": self.TRAILING_MLL,
                "status": self.STATUS_INPROGRESS,
            },
        }
        if self.TRAILING_MLL:
            MIN_MLL_CAP = (
                highest_trailing_balance - MLL_CONSTANT_VALUE
            ) / 100
            context["mll"] = {
                "result": 0 if highest_trailing_balance - validate_equity < 0 else highest_trailing_balance - validate_equity,
                "remaining": validate_equity - MIN_MLL_CAP
                / 100,
                "target": (MIN_MLL_CAP and (highest_trailing_balance - MIN_MLL_CAP) or 0),
                "status": self.STATUS_INPROGRESS,
            }
            context["mll"]["threshold"] = MIN_MLL_CAP

            if MIN_MLL_CAP and (validate_equity < MIN_MLL_CAP or validate_balance < MIN_MLL_CAP):
                if validate_equity < MIN_MLL_CAP:
                    context["mll"]["result"] = highest_trailing_balance - validate_equity
                else:
                    context["mll"]["result"] = highest_trailing_balance - validate_balance
                context["mll"]["status"] = self.STATUS_FAILED
                self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
                breached_at = json.dumps(self.validate_data)

                context["is_disqualified"] = True

        MIN_DD_CAP = (eod_balance * min_daily_loss_cap) / 100
        context["max_daily_loss"]["target"] = eod_balance - MIN_DD_CAP

        context["max_daily_loss"]["result"] = eod_balance - validate_equity
        context["max_daily_loss"]["remaining"] = validate_equity - MIN_DD_CAP

        # Max loss validation
        context["max_loss"]["result"] = (
            0 if ACCOUNT_SIZE - validate_equity < 0 else ACCOUNT_SIZE - validate_equity
        )
        if validate_equity < MINI_DRAWDOWN_CAP or validate_balance < MINI_DRAWDOWN_CAP:
            if validate_equity < MINI_DRAWDOWN_CAP:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_equity
            else:
                context["max_loss"]["result"] = ACCOUNT_SIZE - validate_balance
            context["max_loss"]["status"] = self.STATUS_FAILED
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_loss"] = context["max_loss"]["result"]
            context["is_disqualified"] = True

        # Max daily loss validation
        if validate_equity < MIN_DD_CAP:
            self.validate_data["time"] = str(self.validate_data.pop("utc_time"))
            breached_at = json.dumps(self.validate_data)
            context["breached_max_daily_loss"] = context["max_daily_loss"]["result"]
            context["max_daily_loss"]["status"] = self.STATUS_FAILED
            context["max_daily_loss"]["remaining"] = 0
            context["is_disqualified"] = True
            context["max_loss"]["result"] = (
                0
                if ACCOUNT_SIZE - validate_equity < 0
                else ACCOUNT_SIZE - validate_equity
            )
            context["breached_max_loss"] = context["max_loss"]["result"]

        if context["is_disqualified"]:
            context["status"] = self.STATUS_FAILED
            context["breached_at"] = breached_at

        return context


    def validate_profit_target(self):
        q = 'SELECT "challenge_tradelockeraccount"."status", "challenge_challengemodel"."Evaluation_Phase_1", \
            "challenge_challengemodel"."Evaluation_Phase_2", "challenge_challengemodel"."account_balance" FROM "challenge_tradelockeraccount" LEFT OUTER JOIN \
            "challenge_challengemodel" ON ("challenge_tradelockeraccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_tradelockeraccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))

        status = data[0]
        eval1 = data[1]
        eval2 = data[2]
        account_size = int(data[3])

        equity = self.validate_data["equity"]
        target = math.inf
        if status == "Evaluation":
            target = int(eval1)
        elif status in ["Verification", "Verification 2"]:
            target = int(eval2)
        elif status == "Funded":
            target = math.inf

        pnl = equity - account_size
        context = {"status": self.STATUS_INPROGRESS, "phase": status, "result": pnl}
        if pnl >= target:
            context["status"] = self.STATUS_SUCCESS
        return context

    def validate_trading_days(self):
        days = set()
        deals = self.deals
        if deals and isinstance(deals, list):
            for deal in deals:
                if deal["side"] in ["Buy", "Sell"]:
                    try:
                        open_date = str(
                            convert_to_mt5_server_time(
                                datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%S.%fZ"
                                )
                                if "." in deal["tradeDateTime"]
                                else datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%SZ"
                                )
                            ).date()
                        )
                        close_date = str(
                            convert_to_mt5_server_time(
                                datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%S.%fZ"
                                )
                                if "." in deal["tradeDateTime"]
                                else datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%SZ"
                                )
                            ).date()
                        )
                    except:
                        open_date = str(
                            convert_to_mt5_server_time(
                                datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%SZ"
                                )
                            ).date()
                        )
                        close_date = str(
                            convert_to_mt5_server_time(
                                datetime.datetime.strptime(
                                    deal["tradeDateTime"], "%Y-%m-%dT%H:%M:%SZ"
                                )
                            ).date()
                        )
                    days.add(close_date)
                    days.add(open_date)
        q = 'SELECT "challenge_challengemodel"."minimum_trading_days" FROM "challenge_tradelockeraccount" \
            LEFT OUTER JOIN "challenge_challengemodel" ON ("challenge_tradelockeraccount"."challenge_id" = "challenge_challengemodel"."id") \
            WHERE "challenge_tradelockeraccount"."login_id" = (%s)'
        data = db.fetch_one(q, (self.login,))
        minimum_trading_days = data[0]

        context = {
            "status": self.STATUS_INPROGRESS,
            "result": len(days),
            "target": minimum_trading_days,
        }

        if len(days) >= minimum_trading_days:
            context["status"] = self.STATUS_SUCCESS
        return context
    
    def consistency(self):
        start_date = datetime.datetime(2025, 1, 28, 11, 0, 0, 0, pytz.UTC)

        if not self.is_consistent:
            return None
        
        if self.start_date >= start_date:
            return 40
        else:
            if self.STEPS == 1:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.FUNDED:
                    return self.consistency_phase_2
            elif self.STEPS == 2:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
            elif self.STEPS == 3:
                if self.status == self.EVAL_PHASE:
                    return self.consistency_phase_1
                if self.status == self.VERIFICATION_PHASE:
                    return self.consistency_phase_2
                if self.status == self.VERIFICATION2_PHASE:
                    return self.consistency_phase_3
                if self.status == self.FUNDED:
                    return self.consistency_phase_3
        return None

    def check_consistency(self):
        if self.consistency():
            consistency_threshold = self.consistency()
            highest_profit = 0
            total_profit = 0
            trade_history = self.deals
            if not trade_history:
                return (0, 0, True)
            df = pd.DataFrame(trade_history)
            df["server_time_date"] = df["closeDateTime"].apply(
                lambda row: convert_to_mt5_server_time(
                    datetime.datetime.strptime(row.split("+")[0], ("." in row and "%Y-%m-%d %H:%M:%S.%f") or "%Y-%m-%d %H:%M:%S")
                ).date(),
            )
            total_profit = df["netProfit"].sum()
            grouped_df = df.groupby("server_time_date")["netProfit"].sum().reset_index()
            grouped_df = grouped_df[grouped_df["netProfit"]>=0]
            total_profit = grouped_df["netProfit"].sum()
            highest_profit = grouped_df["netProfit"].max()
            if grouped_df.empty:
                highest_profit = 0
            consistency = (total_profit and (highest_profit / total_profit) * 100) or 0
            return (
                consistency_threshold,
                consistency,
                consistency <= consistency_threshold,
            )
        return (0, 0, True)
    

    def check_min_profit_days(self):
        if self.MIN_PROFIT_DAYS:
            df = pd.DataFrame(self.deals)
            target_profit_days = self.MIN_PROFIT_DAYS or 0
            if not df.empty:
                df["server_time_date"] = df["closeDateTime"].apply(
                    lambda row: convert_to_mt5_server_time(
                        datetime.datetime.strptime(row.split("+")[0], ("." in row and "%Y-%m-%d %H:%M:%S.%f") or "%Y-%m-%d %H:%M:%S")
                    ).date(),
                )
                grouped_df = df.groupby('server_time_date')['netProfit'].sum().reset_index()
                grouped_df["0.5_profit"]=None
                for index, row in grouped_df.iterrows():
                        eod_balance, _ = self.get_eod_data(str(row["server_time_date"]))
                        if eod_balance:
                            grouped_df.at[index, '0.5_profit'] = row["netProfit"] >= (eod_balance*self.DAILY_PROFIT_DAY_TARGET)/100
                profit_days = grouped_df['0.5_profit'].sum() or 0
                return (profit_days, profit_days >= target_profit_days)
        return (0, 0)


    def validate_objectives(self):
        try:
            trading_days = 0
            trading_days = self.validate_trading_days()
            drawdown_result = self.validate_drawdowns()
            profit_target = self.validate_profit_target()
            consistency_target, consistency_result, is_consistent = (
                self.check_consistency()
            )
            profit_days, is_min_profit_days = self.check_min_profit_days()
            context = {
                "trading_days": trading_days,
                "drawdown_result": drawdown_result,
                "profit_target": profit_target,
                "martingale": None,
                "min_profit_days": {
                    "target": self.MIN_PROFIT_DAYS,
                    "result": profit_days,
                    "status": (is_min_profit_days and self.STATUS_SUCCESS)
                    or self.STATUS_INPROGRESS,
                },
                "consistency": {
                    "target": consistency_target,
                    "result": consistency_result,
                    "status": (not is_consistent and self.STATUS_INPROGRESS)
                    or self.STATUS_INPROGRESS,
                },
                "overall_status": self.STATUS_INPROGRESS,
            }
            if profit_target and trading_days:
                if (
                    (
                        trading_days["status"]
                        == profit_target["status"]
                        == self.STATUS_SUCCESS
                    )
                    and drawdown_result["status"] != self.STATUS_FAILED
                    and ((
                            self.MIN_PROFIT_DAYS
                            and context["min_profit_days"]["status"] == self.STATUS_SUCCESS
                        )
                        or (not self.MIN_PROFIT_DAYS))
                    and context["consistency"]["status"] != self.STATUS_FAILED
                ):
                    context["overall_status"] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                    context["drawdown_result"]["max_daily_loss"][
                        "status"
                    ] = self.STATUS_SUCCESS
                elif drawdown_result["status"] == self.STATUS_FAILED:
                    context["overall_status"] = self.STATUS_FAILED
                    context["drawdown_result"]["is_disqualified"] = True

            # Update progress to Failed or Success
            if context["overall_status"] in [self.STATUS_FAILED, self.STATUS_SUCCESS]:
                if (
                    context["overall_status"] == self.STATUS_SUCCESS
                    and drawdown_result["account_type"] == "Funded"
                ):
                    return context

                progress = context["overall_status"]
                r = (
                    progress,
                    drawdown_result.get("breached_at", ""),
                    context["drawdown_result"]["is_disqualified"],
                    True,
                    str(drawdown_result.get("breached_max_daily_loss", 0)),
                    float(drawdown_result.get("breached_max_loss", 0.0)),
                    self.login,
                )
                db.update_record(table="public.challenge_tradelockeraccount", data=r, where_clause="login_id = (%s)", where_params=(self.login,))
                self.close_account()

            return context
        except Exception as e:
            self.logger.error(f"Error in validate_objectives: {str(e)}")
