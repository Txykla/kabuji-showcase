import os
import time
from dotenv import load_dotenv
from webull.core.client import ApiClient
from webull.trade.trade_client import TradeClient
from webull.data.data_client import DataClient
from app.dashboard_workspace import load_shared_environment

if load_shared_environment():
    load_dotenv(".env", override=False)

def format_webull_qty(qty: float) -> str:
    """แปลงตัวเลขจำนวนหุ้นให้อยู่ในฟอร์แมตทศนิยมที่ Webull OpenAPI รองรับ (สูงสุด 5 หลัก ป้องกัน 1e-05)"""
    formatted = f"{float(qty):.5f}".rstrip("0").rstrip(".")
    return formatted if formatted else "0"

class WebullService:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return

        self.app_key = os.getenv("WEBULL_APP_KEY")
        self.app_secret = os.getenv("WEBULL_APP_SECRET")
        self.region_id = os.getenv("WEBULL_REGION_ID", "th")
        
        self.client = ApiClient(
            app_key=self.app_key,
            app_secret=self.app_secret,
            region_id=self.region_id
        )
        # Prevent Webull SDK from continuously adding new TimedRotatingFileHandler
        # to the global logger and leaking file descriptors ([Errno 24] Too many open files)
        self.client._file_logger_set = True
        self.client._stream_logger_set = True

        self.trade = TradeClient(self.client)
        self._data_client = None
        self._inst_cache = {}
        
        # ตรวจสอบว่ามี Account ID ที่ถูกต้องหรือไม่ หากเป็น CTH ให้ดึง ID จริงอัตโนมัติ
        env_acc = os.getenv("WEBULL_ACCOUNT_ID", "").strip()
        if env_acc and env_acc.isdigit():
            self.account_id = env_acc
        else:
            self.account_id = self._resolve_real_account_id()

        self._initialized = True

    def _resolve_real_account_id(self) -> str:
        """ดึง Real Account ID จาก Webull ป้องกัน Error 403"""
        try:
            res = self.trade.account_v2.get_account_list()
            data = res.json() if hasattr(res, "json") else res
            if isinstance(data, list) and len(data) > 0:
                acc_id = str(data[0].get("account_id"))
                print(f"✓ ตรวจพบ Real Account ID อัตโนมัติ: {acc_id}")
                return acc_id
        except Exception as e:
            print(f"! ดึง Account ID อัตโนมัติไม่สำเร็จ: {e}")
        return "1240877704434188288"

    def fetch_account_summary(self):
        res = self.trade.account_v2.get_account_balance(account_id=self.account_id)
        return res.json() if hasattr(res, "json") else res

    def fetch_positions(self):
        res = self.trade.account_v2.get_account_position(account_id=self.account_id)
        return res.json() if hasattr(res, "json") else res

    def get_instrument_id(self, symbol: str) -> str:
        sym = symbol.strip().upper()
        if not hasattr(self, "_inst_cache"):
            self._inst_cache = {}
        if sym in self._inst_cache:
            return self._inst_cache[sym]
        try:
            if not getattr(self, "_data_client", None):
                self._data_client = DataClient(self.client)
            res = self._data_client.instrument.get_instrument(symbols=sym)
            data = res.json() if hasattr(res, "json") else res
            if isinstance(data, list) and len(data) > 0:
                inst_id = str(data[0].get("instrument_id", ""))
                if inst_id:
                    self._inst_cache[sym] = inst_id
                    return inst_id
        except Exception as e:
            print(f"! Error fetching instrument_id for {sym}: {e}")
        return ""

    def preview_order(self, orders: list[dict]):
        """ทดสอบ dry-run กับ Webull OpenAPI V3 ก่อนส่งคำสั่งจริงเพื่อตรวจสอบว่าโบรกเกอร์ยอมรับหรือไม่"""
        preview_payloads = []
        for i, ord_data in enumerate(orders):
            sym = ord_data["symbol"].strip().upper()
            inst_id = self.get_instrument_id(sym)
            qty_str = format_webull_qty(ord_data["qty"])
            payload = {
                "client_order_id": ord_data.get("client_order_id") or f"prev_{sym}_{int(time.time() * 1000)}_{i}",
                "symbol": sym,
                "quantity": qty_str,
                "qty": qty_str,
                "entrust_type": "QTY",
                "side": ord_data["side"].upper(),
                "order_type": ord_data["order_type"].upper(),
                "time_in_force": "DAY",
                "support_trading_session": "CORE",
                "market": "US",
                "instrument_type": "EQUITY"
            }
            if inst_id:
                payload["instrument_id"] = inst_id
            if ord_data.get("order_type", "").upper() == "LIMIT":
                payload["limit_price"] = str(ord_data["price"])
            preview_payloads.append(payload)

        try:
            res = self.trade.order_v3.preview_order(
                account_id=self.account_id,
                preview_orders=preview_payloads
            )
            return {"passed": True, "detail": res.json() if hasattr(res, "json") else res}
        except Exception as exc:
            return {"passed": False, "error": str(exc)}

    def place_batch_orders(self, orders: list[dict]):
        results = []
        for i, ord_data in enumerate(orders):
            sym = ord_data["symbol"].strip().upper()
            try:
                inst_id = self.get_instrument_id(sym)
                client_order_id = ord_data.get("client_order_id") or f"cli_{sym}_{int(time.time() * 1000)}_{i}"
                qty_str = format_webull_qty(ord_data["qty"])
                order_payload = {
                    "client_order_id": client_order_id,
                    "symbol": sym,
                    "quantity": qty_str,
                    "qty": qty_str,
                    "entrust_type": "QTY",
                    "side": ord_data["side"].upper(),
                    "order_type": ord_data["order_type"].upper(),
                    "time_in_force": "DAY",
                    "support_trading_session": "CORE",
                    "market": "US",
                    "instrument_type": "EQUITY"
                }
                if inst_id:
                    order_payload["instrument_id"] = inst_id
                if ord_data.get("order_type", "").upper() == "LIMIT":
                    order_payload["limit_price"] = str(ord_data["price"])

                response = self.trade.order_v3.place_order(
                    account_id=self.account_id,
                    new_orders=[order_payload]
                )
                res_data = response.json() if hasattr(response, "json") else response
                results.append({"symbol": sym, "status": "SUCCESS", "detail": res_data, "client_order_id": client_order_id})
            except Exception as exc:
                results.append({"symbol": sym, "status": "FAILED", "detail": str(exc), "client_order_id": ord_data.get("client_order_id")})
        return results

    def get_order_detail(self, client_order_id: str):
        """ดึงข้อมูลสถานะล่าสุดของ Order จาก Webull OpenAPI V3 โดยใช้ client_order_id"""
        try:
            res = self.trade.order_v3.get_order_detail(
                account_id=self.account_id,
                client_order_id=client_order_id
            )
            return res.json() if hasattr(res, "json") else res
        except Exception as e:
            return {"error": str(e), "orders": []}

    def get_open_orders(self, page_size: int = 20):
        """ดึงรายการ Open / Pending Orders จาก Webull OpenAPI V3"""
        try:
            res = self.trade.order_v3.get_order_open(
                account_id=self.account_id,
                page_size=max(10, min(100, page_size))
            )
            return res.json() if hasattr(res, "json") else res
        except Exception as e:
            return {"error": str(e), "orders": []}

    def get_order_history(self, page_size: int = 20, start_date: str = None, end_date: str = None):
        """ดึงประวัติคำสั่งซื้อขายย้อนหลังจาก Webull OpenAPI V3"""
        try:
            res = self.trade.order_v3.get_order_history(
                account_id=self.account_id,
                page_size=max(10, min(100, page_size)),
                start_date=start_date,
                end_date=end_date
            )
            return res.json() if hasattr(res, "json") else res
        except Exception as e:
            return {"error": str(e), "orders": []}

    def cancel_order(self, client_order_id: str):
        """ยกเลิกคำสั่งซื้อขายผ่าน Webull OpenAPI V3"""
        try:
            res = self.trade.order_v3.cancel_order(
                account_id=self.account_id,
                client_order_id=client_order_id
            )
            return res.json() if hasattr(res, "json") else res
        except Exception as e:
            raise RuntimeError(f"Webull cancel failed: {e}")
