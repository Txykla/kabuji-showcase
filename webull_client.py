import os
import json
from dotenv import load_dotenv
from config import settings
from webull.core.client import ApiClient
from webull.trade.trade_client import TradeClient

load_dotenv(".env")

app_key = os.getenv("WEBULL_APP_KEY")
app_secret = os.getenv("WEBULL_APP_SECRET")
region_id = os.getenv("WEBULL_REGION_ID", "th")

client = ApiClient(app_key=app_key, app_secret=app_secret, region_id=region_id)
trade = TradeClient(client)

print("=== 1. แกะข้อมูล JSON จาก Account List ===")
account_list_raw = trade.account_v2.get_account_list()

# แปลง Response เป็น JSON dict/list
if hasattr(account_list_raw, "json"):
    account_data = account_list_raw.json()
else:
    account_data = json.loads(account_list_raw.text)

print("Account Data ที่ได้จาก Webull:")
print(json.dumps(account_data, indent=2, ensure_ascii=False))

# ค้นหา account_id จากโครงสร้างข้อมูลที่แท้จริง
real_account_id = None
if isinstance(account_data, list) and len(account_data) > 0:
    real_account_id = account_data[0].get("account_id")
elif isinstance(account_data, dict):
    # รองรับกรณีที่ข้อมูลถูกหุ้มด้วย key เช่น data, result หรือ account_list
    items = account_data.get("data") or account_data.get("account_list") or [account_data]
    if isinstance(items, list) and len(items) > 0:
        real_account_id = items[0].get("account_id")
    else:
        real_account_id = account_data.get("account_id")

print(f"\n-> Real Account ID: {real_account_id}")

if real_account_id:
    print("\n=== 2. ดึง Position ปัจจุบัน ===")
    pos_raw = trade.account_v2.get_account_position(account_id=real_account_id)
    pos_data = pos_raw.json() if hasattr(pos_raw, "json") else pos_raw
    print("Positions Data:")
    print(pos_data)

    print("\n=== 3. ดึง Balance บัญชี ===")
    bal_raw = trade.account_v2.get_account_balance(account_id=real_account_id)
    bal_data = bal_raw.json() if hasattr(bal_raw, "json") else bal_raw
    print("Balance Data:")
    print(bal_data)