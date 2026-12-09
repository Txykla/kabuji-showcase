import asyncio
import time
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.database import SessionLocal, MuseAlert, MuseAlertEvent
from app.routers.muse import get_current_price, get_market_session_info

_EVALUATOR_RUNNING = False

async def evaluate_active_alerts_once():
    """ตรวจสอบเงื่อนไข Alert ที่ active ทั้งหมดเทียบกับราคาตลาดปัจจุบัน 1 รอบ"""
    db: Session = SessionLocal()
    try:
        active_alerts = db.query(MuseAlert).filter(MuseAlert.active == True).all()
        if not active_alerts:
            return 0

        triggered_count = 0
        dirty = False
        now_utc = datetime.now(timezone.utc)
        for alert in active_alerts:
            # ตรวจสอบวันหมดอายุถ้ามีการกำหนด (รองรับทั้ง naive และ aware datetime)
            if alert.expires_at:
                exp = alert.expires_at if alert.expires_at.tzinfo else alert.expires_at.replace(tzinfo=timezone.utc)
                if exp < now_utc:
                    alert.active = False
                    dirty = True
                    continue

            current_px = get_current_price(alert.symbol)
            if current_px <= 0:
                continue

            target_px = float(alert.price)
            cond = alert.condition.strip()
            is_triggered = False

            if cond == ">=" and current_px >= target_px:
                is_triggered = True
            elif cond == "<=" and current_px <= target_px:
                is_triggered = True

            if is_triggered:
                # ป้องกันการบันทึก Event ซ้ำสำหรับ alert เดิมที่ยัง unacked อยู่
                existing_unacked = db.query(MuseAlertEvent).filter(
                    MuseAlertEvent.alert_id == alert.id,
                    MuseAlertEvent.acknowledged == False
                ).first()

                if not existing_unacked:
                    event = MuseAlertEvent(
                        portfolio=(getattr(alert, "portfolio", None) or "main"),
                        alert_id=alert.id,
                        symbol=alert.symbol,
                        condition=cond,
                        target_price=target_px,
                        price_at_trigger=current_px,
                        triggered_at=now_utc,
                        acknowledged=False
                    )
                    db.add(event)
                    triggered_count += 1
                    dirty = True
                    try:
                        print(f"[MUSE ALERT TRIGGERED] {alert.symbol} {cond} ${target_px:.2f} (Current: ${current_px:.2f}) -> Event Created")
                    except Exception:
                        pass

                if alert.one_shot:
                    alert.active = False
                    dirty = True

        if dirty or triggered_count > 0:
            db.commit()
        return triggered_count
    except Exception as e:
        db.rollback()
        try:
            print(f"! Alert Evaluator Error: {e}")
        except Exception:
            pass
        return 0
    finally:
        db.close()

async def reconcile_pending_orders_once():
    """ตรวจสอบและ Reconcile Live Orders ที่ยังค้างอยู่กับ Webull OpenAPI V3 อัตโนมัติ"""
    loop = asyncio.get_running_loop()
    db: Session = SessionLocal()
    try:
        from app.services.reconciliation import reconcile_all_pending_live_orders
        reconciled = await loop.run_in_executor(None, reconcile_all_pending_live_orders, db)
        if reconciled:
            print(f"[MUSE LIVE RECONCILIATION] Reconciled {len(reconciled)} orders with Webull")
        return len(reconciled)
    except Exception as e:
        print(f"! Live order reconciliation error: {e}")
        return 0
    finally:
        db.close()

async def evaluate_drawdown_and_snapshot_once():
    """บันทึกประวัติ NAV Snapshot และตรวจสอบ Auto Max-Drawdown Kill Switch อัตโนมัติ"""
    loop = asyncio.get_running_loop()
    def _do_snapshot():
        from app.database import SessionLocal, list_all_muse_portfolios
        from app.routers.muse import record_muse_nav_snapshot, get_muse_config
        db = SessionLocal()
        try:
            # Snapshot NAV + Auto-Kill-Switch แยกกันทุก portfolio ในระบบ
            pfs = list_all_muse_portfolios(db)
            for pf in pfs:
                try:
                    cfg = get_muse_config(db, portfolio=pf)
                    mode = "paper" if pf != "main" else cfg.mode
                    record_muse_nav_snapshot(db, mode, force=False, portfolio=pf)
                except Exception as exc:
                    db.rollback()
                    print(f"! NAV snapshot error ({pf}): {exc}")
        finally:
            db.close()
    try:
        await loop.run_in_executor(None, _do_snapshot)
    except Exception as e:
        pass

_LAST_PORTFOLIO_SYNC_TIME = 0.0

async def auto_sync_webull_portfolio_once(force: bool = False):
    """
    ซิงค์ข้อมูลพอร์ต Webull (ยอดเงินและรายการหุ้น) เข้าสู่ PostgreSQL อัตโนมัติ:
    - ช่วงตลาดเปิดหรือซื้อขายล่วงหน้า (PRE_MARKET, REGULAR, AFTER_HOURS): ซิงค์ทุกๆ 5 นาที (300 วินาที)
    - ช่วงตลาดปิด (CLOSED): ซิงค์ทุกๆ 15 นาที (900 วินาที) เพื่อประหยัดโควต้า API
    """
    global _LAST_PORTFOLIO_SYNC_TIME
    now = time.time()
    market_info = get_market_session_info()
    session = market_info.get("session", "CLOSED")

    interval = 300 if session in ("REGULAR", "PRE_MARKET", "AFTER_HOURS") else 900
    if not force and (now - _LAST_PORTFOLIO_SYNC_TIME) < interval:
        return None

    loop = asyncio.get_running_loop()

    def _do_sync():
        from app.database import SessionLocal
        from app.routers.trade import execute_webull_portfolio_sync
        db = SessionLocal()
        try:
            return execute_webull_portfolio_sync(db)
        finally:
            db.close()

    try:
        res = await loop.run_in_executor(None, _do_sync)
        _LAST_PORTFOLIO_SYNC_TIME = now
        print(
            f"[WEBULL AUTO-SYNC] Portfolio synced ({session} session). "
            f"Snapshot #{res.get('snapshot_id')} ({res.get('positions_synced')} holdings, MV: {res.get('market_value')})"
        )
        return res
    except Exception as e:
        print(f"! [WEBULL AUTO-SYNC NOTICE] Skipping auto-sync tick: {e}")
        return None

async def alert_evaluator_loop(interval_seconds: int = 60):
    """Loop ตรวจสอบราคา, Reconcile, Auto-Sync พอร์ต Webull และคำนวณ Max Drawdown เบื้องหลัง ทุกๆ interval_seconds"""
    global _EVALUATOR_RUNNING
    if _EVALUATOR_RUNNING:
        return
    _EVALUATOR_RUNNING = True

    try:
        print("[MUSE] Background Price Alert, Order Reconciler, NAV Tracker & Webull Auto-Sync started.")
    except Exception:
        pass

    while _EVALUATOR_RUNNING:
        try:
            # เช็คเฉพาะช่วงที่ตลาดเปิด หรือทดสอบทุกช่วงเวลา
            market_info = get_market_session_info()
            # ทำงานทุกเวลาที่มี active alert เพื่อให้รองรับทั้ง pre/regular/after-hours
            await evaluate_active_alerts_once()
            await reconcile_pending_orders_once()
            await evaluate_drawdown_and_snapshot_once()
            await auto_sync_webull_portfolio_once()
        except Exception as e:
            try:
                print(f"! Background loop error: {e}")
            except Exception:
                pass
        await asyncio.sleep(interval_seconds)

def stop_alert_evaluator():
    global _EVALUATOR_RUNNING
    _EVALUATOR_RUNNING = False
