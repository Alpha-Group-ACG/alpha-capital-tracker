"""
Common API client implementations
"""
import requests
import logging
from typing import Dict
from .config import config
from .database import mongo_manager
import pandas as pd

logger = logging.getLogger(__name__)

class BaseAPIClient:
    
    def __init__(self, base_url: str, api_key: str = None, headers: Dict = None):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.session = requests.Session()
        
        default_headers = {
            'Content-Type': 'application/json',
        }
        
        if headers:
            default_headers.update(headers)
        
        self.session.headers.update(default_headers)
    
    def _make_request(self, method: str, endpoint: str, **kwargs) -> requests.Response:
        """Make HTTP request with error handling"""
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        
        try:
            response = self.session.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except requests.exceptions.RequestException as e:
            logger.error(f"API request failed: {method} {url} - {e}")
            raise
    
    def get(self, endpoint: str, params: Dict = None) -> Dict:
        response = self._make_request('GET', endpoint, params=params)
        return response.json() if response.content else {}
    
    def post(self, endpoint: str, data: Dict = None, json_data: Dict = None) -> Dict:
        kwargs = {}
        if data:
            kwargs['data'] = data
        if json_data:
            kwargs['json'] = json_data
        
        response = self._make_request('POST', endpoint, **kwargs)
        return response.json() if response.content else {}
    
    def put(self, endpoint: str, data: Dict = None, json_data: Dict = None) -> Dict:
        kwargs = {}
        if data:
            kwargs['data'] = data
        if json_data:
            kwargs['json'] = json_data
        
        response = self._make_request('PUT', endpoint, **kwargs)
        return response.json() if response.content else {}
    
    def delete(self, endpoint: str) -> bool:
        response = self._make_request('DELETE', endpoint)
        return response.status_code in [200, 204]
    
    
class BackendAPI(BaseAPIClient):
    
    def __init__(self):
        self.headers = {
            'Authorization': f'Bearer {config.backend_api_key}',
            'Content-Type': 'application/json'
        }
        super().__init__(
            base_url='https://backend.alphacapitalgroup.uk',
            headers=self.headers
        )

    def close_account(self, login, platform="mt5"):
        url = f"/close/account/"
        data = {"login_id": login, "platform": platform}
        result = self.post(url=url, json_data=data)
        return result



class MT5Client(BaseAPIClient):
    
    def __init__(self):
        self.headers = {
            'Authorization': f'Bearer {config.mt5_api_key}',
            'Content-Type': 'application/json'
        }
        super().__init__(
            base_url='https://acg-mt5.tfb-api.com/api/mt5',
            headers=self.headers
        )

    def get_account_balance(self, login):
        url = f"accounts/{login}/balance?requestType=FromServer"
        result = self.get(url=url)
        return result
    
    def get_deals(self, login):
        url = f"accounts/{login}/deals"
        result = self.get(url=url)
        return result
    
    def close_orders_and_positions(self, login):
        url = f"accounts/{login}/positions/close/all"
        result = self.post(url=url, json_data={"value": "close orders"})
        return result
    
    def read_only_state(self, login):
        url = f"accounts/{login}/readonly"
        result = self.post(url=url, json_data={"value": True})
        return result

    
class CTraderClient(BaseAPIClient):
    def __init__(self):
        self.headers = {
            'x-api-key': f'{config.ctrader_api_key}',
            'Content-Type': 'application/json'
        }
        super().__init__(
            base_url='https://ctrader.alphacapitalgroup.uk',
            headers=self.headers
        )
    
    def get_account_balance(self, login):
        url = self.base_url + f"/get-balance-equity/{login}"
        result = self.get(url=url)
        return result
    
    def get_deals(self, login):
        url = f"/trader-deals?login_id={login}"
        result = self.get(url=url)
        return result
    
    def close_orders_and_positions(self, login):
        url = f'/close-all-position/?login_id={login}'
        result = self.post(url=url)
        return result
    
    def read_only_state(self, login):
        url = f"/read-only-state/{login}"
        result = self.post(url=url, json_data={"value": True})
        return result
    
class DXTradeClient(BaseAPIClient):
    def __init__(self):
        self.headers = {
            'x-api-key': f'{config.dxtrade_api_key}',
            'Content-Type': 'application/json'
        }
        self.clearing_code = "default"
        super().__init__(
            base_url='https://dx-api.alphacapitalgroup.uk',
            headers=self.headers
        )
    
    def get_account_balance(self, login):
        url = f"/api/dx-trader/crm/trading/balance/{self.clearing_code}/{login}/"
        result = self.get(url=url)
        return result

    def get_deals(self, login):
        url = f"/api/dx-trader/crm/trading/deals/{self.clearing_code}/{login}/"
        result = self.get(url=url)
        return result

    def close_orders_and_positions(self, login):
        url = f"/api/dx-trader/crm/trading/expire_single/{login}/"
        result = self.post(url=url, json_data={"clearing_code": self.clearing_code, "expire": True, "days": 0})
        return result

    def read_only_state(self, login):
        url = f"/api/dx-trader/crm/trading/read_only_single/{login}/"
        result = self.post(url=url, json_data={"clearing_code": self.clearing_code, "read_only": True})
        return result

class TradeLockerClient(BaseAPIClient):
    def __init__(self):
        self.headers = {
            'accept': 'application/json',
            'brand-api-key': f'{config.tradelocker_api_key}',
            'Content-Type': 'application/json'
        }
        self.account_balances_collection = mongo_manager.get_collection(db_name="tradelocker", collection_name="tradelocker.account_balances")
        self.trade_history_collection = mongo_manager.get_collection(db_name="tradelocker", collection_name="trade_history")
        super().__init__(
            base_url='https://api.tradelocker.com',
            headers=self.headers
        )
    
    def get_account_balance(self, login):
        data = list(self.account_balances_collection.find({"accountId":login}))
        if data:
            data = data[0]
            data.pop("_id")
            data["balance"] = float(data["balance"])
            data["equity"] = float(data["equity"])
            return data
        else:
            return None

    def get_deals(self, login):
        data = list(self.trade_history_collection.find({"accountId":login}))
        if data:
            df = pd.DataFrame(data)
            df.drop(columns=["_id"], errors="ignore", inplace=True)
            return df.to_dict(orient="records")
        else:
            return None

    def close_orders_and_positions(self, login):
        url = f"/brand-api/v1/accounts/close-all-positions"
        payload = {"accountId": login}
        request_object = self.post(url=url, json_data=payload)
        return request_object

    def read_only_state(self, login):
        url = f"/brand-api/v1/accounts/read-only"
        payload = {"accountId": login}
        request_object = self.put(url=url, json_data=payload)
        return request_object

    
backend_client = BackendAPI()
mt5_client = MT5Client()
ctrader_client = CTraderClient()
dxtrade_client = DXTradeClient()
tradelocker_client = TradeLockerClient()