import os
import sys
import time
from datetime import datetime

# Set stdout/stderr encoding to utf-8 for Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Set up project path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from dotenv import load_dotenv
load_dotenv(os.path.join(BASE_DIR, ".env"))

print("=" * 60)
print("🚀 เริ่มกระบวนการ Sync ข้อมูลพอร์ต Webull เข้า Neon Database")
print("=" * 60)

print("\n[1/4] กำลังเริ่มต้น WebullService...")
print("⚠️ หากระบบต้องการ 2FA: กรุณาเปิดแอป Webull บนมือถือแล้วกด Approve / ยืนยัน ภายใน 5 นาที")

try:
    from app.services.webull_service import WebullService
    from app.database import SessionLocal, PortfolioSnapshot, PositionRecord, classify_stock_theme

    service = WebullService()
    print(f"✓ เชื่อมต่อ Webull สำเร็จ! Account ID: {service.account_id}")

    print("\n[2/4] กำลังดึงข้อมูล Balance และ Positions จาก Webull...")
    bal_data = service.fetch_account_summary()
    pos_data = service.fetch_positions()

    total_mv = float(bal_data.get("total_market_value", 0.0))
    total_cash = float(bal_data.get("total_cash_balance", 0.0))
    total_pnl = float(bal_data.get("total_unrealized_profit_loss", 0.0))
    currency = bal_data.get("total_asset_currency", "THB")

    print(f"✓ ดึงข้อมูลสำเร็จ: มูลค่ารวม {total_mv:,.2f} {currency}, เงินสด {total_cash:,.2f} {currency}")
    print(f"✓ พบรายการหุ้นทั้งหมด: {len(pos_data)} รายการ")

    print("\n[3/4] กำลังจัดหมวดหมู่ธีมหุ้น (classify_stock_theme)...")
    all_symbols = [
        p.get("ticker", p.get("symbol", "")).strip().upper()
        for p in pos_data
        if p.get("ticker") or p.get("symbol")
    ]
    themes_map = classify_stock_theme(all_symbols) if all_symbols else {}
    print(f"✓ วิเคราะห์ธีมเรียบร้อยสำหรับ {len(themes_map)} หุ้น")

    print("\n[4/4] กำลังบันทึก Snapshot และ Positions ลง Neon Database...")
    db = SessionLocal()
    try:
        snapshot = PortfolioSnapshot(
            account_id=service.account_id,
            total_market_value=total_mv,
            total_cash_balance=total_cash,
            total_unrealized_pnl=total_pnl,
            currency=currency,
        )
        db.add(snapshot)
        db.flush()

        for p in pos_data:
            sym = p.get("ticker", p.get("symbol", "")).strip().upper()
            qty = float(p.get("quantity", 0.0))
            last_px = float(p.get("last_price", 0.0))
            pos_rec = PositionRecord(
                snapshot_id=snapshot.id,
                position_id=p.get("position_id"),
                symbol=sym,
                instrument_type=p.get("instrument_type", "EQUITY"),
                quantity=qty,
                cost_price=float(p.get("cost_price", 0.0)),
                last_price=last_px,
                market_value=float(p.get("market_value", round(qty * last_px, 2))),
                unrealized_pnl=float(p.get("unrealized_profit_loss", 0.0)),
                currency=p.get("currency", "USD"),
                investment_theme=themes_map.get(sym, "General Equity"),
            )
            db.add(pos_rec)

        db.commit()
        print(f"\n🎉 สำเร็จเรียบร้อย! สร้าง Snapshot ID: {snapshot.id}")
        print(f"📅 บันทึกเมื่อ: {snapshot.recorded_at}")
        print(f"📊 จำนวนหุ้นที่บันทึก: {len(pos_data)} ตัว")
    finally:
        db.close()

except Exception as e:
    print(f"\n❌ เกิดข้อผิดพลาด: {e}")
    sys.exit(1)
