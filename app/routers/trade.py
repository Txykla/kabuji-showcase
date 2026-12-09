import os
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

# นำเข้าโมเดลและฟังก์ชันจัดธีม (ตั้งชื่อให้ตรงกับที่คุณใช้ใน database.py)
from app.database import SessionLocal, PortfolioSnapshot, PositionRecord, OrderHistory, MusePosition, classify_stock_theme, sync_postgres_sequences
from app.services.webull_service import WebullService
from app.auth import (
    verify_human_auth,
    get_auth_role,
    authenticate_credential,
    extract_token,
    get_vault_security_summary,
    update_vault_credential,
    SERVICE_HUMAN,
    SERVICE_MUSE,
    SERVICE_MUSE_READ
)

router = APIRouter(prefix="/api/v1/trade", tags=["Private Trading Desk"])

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class AuthRoleRequest(BaseModel):
    token: Optional[str] = None

class DashboardLoginRequest(AuthRoleRequest):
    enable_actions: bool = True


def _reject_beta_on_trade_auth(request: Request, candidate_token: Optional[str] = None) -> None:
    from app.services.beta_auth import (
        BETA_AGENT_PREFIX,
        BETA_SESSION_PREFIX,
        extract_beta_credential_from_request,
    )

    beta_tok, _ = extract_beta_credential_from_request(request)
    raw = (candidate_token or "").strip()
    if beta_tok is not None or raw.startswith(BETA_SESSION_PREFIX) or raw.startswith(BETA_AGENT_PREFIX):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Beta credentials cannot access legacy trading-desk role endpoints",
        )


def _retired_browser_auth_response(detail: str) -> JSONResponse:
    resp = JSONResponse(
        status_code=410,
        content={"detail": detail},
        headers={"Cache-Control": "no-store"},
    )
    resp.delete_cookie(key="webool_session", path="/", httponly=True, samesite="lax")
    return resp


@router.post("/dashboard-session")
def dashboard_login(request: Request, payload: Optional[DashboardLoginRequest] = None):
    _reject_beta_on_trade_auth(request, payload.token if payload else None)
    return _retired_browser_auth_response(
        "Gone: Legacy dashboard session issuance has been retired; sign in via /login (Google Owner Login)"
    )


@router.get("/dashboard-session")
def dashboard_session(request: Request, token: Optional[str] = Query(None)):
    candidate = extract_token(
        request.headers.get("authorization"),
        request.headers.get("x-admin-token"),
        request.headers.get("x-muse-token"),
    ) or token
    _reject_beta_on_trade_auth(request, candidate)
    return _retired_browser_auth_response(
        "Gone: Legacy dashboard session endpoint has been retired; sign in via /login (Google Owner Login)"
    )


@router.post("/auth-role")
def post_check_auth_role(request: Request, payload: Optional[AuthRoleRequest] = None):
    """Legacy browser role-cookie endpoint retired (HTTP 410 Gone); preserves Beta 403 refusal."""
    _reject_beta_on_trade_auth(request, payload.token if payload else None)
    return _retired_browser_auth_response(
        "Gone: Legacy browser role login /api/v1/trade/auth-role has been retired; sign in via /login"
    )


@router.get("/auth-role")
def check_auth_role(
    request: Request,
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None)
):
    """Legacy role verification endpoint retired (HTTP 410 Gone); preserves Beta 403 refusal."""
    extracted = extract_token(authorization, x_admin_token, x_muse_token) or token
    _reject_beta_on_trade_auth(request, extracted)
    return _retired_browser_auth_response(
        "Gone: Legacy role verification endpoint /api/v1/trade/auth-role has been retired; use /auth/me"
    )


@router.post("/logout")
def post_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    """ออกจากระบบ ลบ Session Cookie และคืนสถานะสำเร็จ"""
    _reject_beta_on_trade_auth(request)
    from app.auth import _owner_cookie_present
    from app.services.dashboard_sessions import revoke_session
    from app.services.owner_auth import logout_owner_session

    if _owner_cookie_present(request):
        logout_owner_session(db, request=request, response=response)
    else:
        revoke_session(extract_token(request.headers.get("authorization")))
        response.delete_cookie(key="webool_session", path="/", httponly=True, samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    return {"status": "success", "message": "ออกจากระบบเรียบร้อยแล้ว"}

class UpdateCredentialRequest(BaseModel):
    target: str = Field(..., description="HUMAN_MASTER, MUSE_TRADER, or MUSE_READER")
    new_secret: str = Field(..., min_length=8, description="New password or token (min 8 chars)")

@router.get("/vault-status", dependencies=[Depends(verify_human_auth)])
def get_vault_status(response: Response):
    """ดูสถานะการเข้ารหัส PBKDF2 + Fernet AES ของ Key Vault ในฐานข้อมูล"""
    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "success",
        **get_vault_security_summary()
    }

@router.post("/update-credentials", dependencies=[Depends(verify_human_auth)])
def change_vault_credentials(payload: UpdateCredentialRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    """เปลี่ยนรหัสผ่าน Master Key หรือ Muse Token พร้อมเข้ารหัสลงตาราง api_token_vault ทันที"""
    target_map = {
        "HUMAN_MASTER": SERVICE_HUMAN,
        "MUSE_TRADER": SERVICE_MUSE,
        "MUSE_READER": SERVICE_MUSE_READ
    }
    svc = target_map.get(payload.target.strip().upper())
    if not svc:
        raise HTTPException(status_code=400, detail="Invalid target. Use HUMAN_MASTER, MUSE_TRADER, or MUSE_READER")
    try:
        res = update_vault_credential(svc, payload.new_secret)
        return {
            "status": "success",
            "message": f"อัปเดตและเข้ารหัส {payload.target} เรียบร้อยแล้ว",
            "detail": res
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

import time

class OrderRequest(BaseModel):
    symbol: str
    side: str
    order_type: str
    price: float
    qty: float
    is_dry_run: bool = False

@router.post("/batch-order", dependencies=[Depends(verify_human_auth)])
def send_batch_orders(orders: List[OrderRequest], db: Session = Depends(get_db)):
    payload = [o.model_dump() for o in orders]

    # Guard ป้องกันคำสั่งขาย (SELL / ขายตาม Theme) ล้ำเข้าไปขายหุ้นที่ Muse ถือในโหมด LIVE
    sell_orders = [o for o in orders if o.side.strip().upper() == "SELL"]
    if sell_orders:
        snapshot = db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.recorded_at.desc()).first()
        if snapshot:
            snap_positions = {
                p.symbol.strip().upper(): float(p.quantity)
                for p in db.query(PositionRecord).filter(PositionRecord.snapshot_id == snapshot.id).all()
            }
            muse_live_positions = {
                mp.symbol.strip().upper(): float(mp.quantity)
                for mp in db.query(MusePosition).filter(MusePosition.mode == "live", MusePosition.quantity > 0).all()
            }
            for so in sell_orders:
                sym_u = so.symbol.strip().upper()
                muse_q = muse_live_positions.get(sym_u, 0.0)
                if muse_q > 0:
                    total_q = snap_positions.get(sym_u, 0.0)
                    personal_avail = max(0.0, round(total_q - muse_q, 6))
                    if (float(so.qty) - personal_avail) > 1e-6:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"Sub-Ledger Isolation Guard: หุ้น {sym_u} มีส่วนของ Muse (LIVE) ถืออยู่ {muse_q} หุ้น "
                                f"คุณสามารถขายส่วนของพอร์ตตัวเองได้สูงสุด {personal_avail} หุ้น (คุณสั่งขาย {so.qty} หุ้น)"
                            )
                        )
    
    # ดึงค้นและจำแนกธีมหุ้นสำหรับคำสั่งซื้อ (BUY) ทันทีผ่าน Gemini API พร้อมบันทึกลง Neon DB (stock_themes)
    buy_symbols = [o.symbol.strip().upper() for o in orders if o.side.upper() == "BUY"]
    if buy_symbols:
        try:
            classify_stock_theme(buy_symbols, db_session=db)
        except Exception as e:
            print(f"! Pre-order theme classification warning: {e}")

    # ตรวจสอบว่าเป็นการทดสอบแบบจำลอง (Dry-Run Simulation) หรือไม่
    is_dry_run = any(o.is_dry_run for o in orders)
    if is_dry_run:
        results = []
        for i, o in enumerate(orders):
            est_val = round(float(o.price) * float(o.qty), 2)
            results.append({
                "symbol": o.symbol,
                "status": "SIMULATED_SUCCESS",
                "side": o.side,
                "order_type": o.order_type,
                "price": o.price,
                "qty": o.qty,
                "est_value_usd": est_val,
                "detail": f"[DRY-RUN] จำลองคำสั่ง {o.side} {o.qty} หุ้น @ ${o.price} (มูลค่า ${est_val} USD) ผ่านการตรวจสอบแล้ว ไม่มีการตัดเงินหรือหุ้นจริง 100%"
            })
        return {
            "mode": "DRY_RUN",
            "message": "จำลองคำสั่งซื้อขายสำเร็จเรียบร้อย (ระบบทดสอบ 100% ปลอดภัย)",
            "results": results
        }

    # โหมดส่งคำสั่งจริงไปยัง Webull (Live Mode)
    service = WebullService()
    results = service.place_batch_orders(payload)
    
    for i, res in enumerate(results):
        ord_info = payload[i] if i < len(payload) else {}
        if res.get("status") == "SUCCESS":
            actual_cid = res.get("client_order_id") or f"cli_{res['symbol']}_{int(time.time() * 1000)}_{i}"
            rec = OrderHistory(
                account_id=service.account_id,
                order_id=actual_cid,
                symbol=res["symbol"],
                side=ord_info.get("side", "BUY"),
                order_type=ord_info.get("order_type", "LIMIT"),
                price=float(ord_info.get("price", 0.0)),
                quantity=float(ord_info.get("qty", 1.0)),
                status="SUBMITTED"
            )
            db.add(rec)
    db.commit()
    return {"mode": "LIVE", "results": results}

def execute_webull_portfolio_sync(db: Session) -> dict:
    """
    ซิงค์ข้อมูลพอร์ต Webull เข้าสู่ฐานข้อมูล PostgreSQL แบบสมบูรณ์:
    1. ซิงค์ Postgres sequence counters ป้องกัน ID ชน
    2. ดึงยอดเงิน ยอดประเมินพอร์ต และรายการหุ้นสดจาก Webull OpenAPI V2
    3. บันทึก PortfolioSnapshot และ PositionRecords ลงฐานข้อมูล
    4. จำแนก Theme การลงทุนอัตโนมัติผ่าน Gemini / Cache
    """
    sync_postgres_sequences()
    service = WebullService()
    bal_data = service.fetch_account_summary()
    pos_data = service.fetch_positions()

    if not isinstance(bal_data, dict):
        raise HTTPException(status_code=502, detail=f"Unexpected account summary response from Webull: {bal_data}")
    if isinstance(pos_data, dict) and ("error_code" in pos_data or "msg" in pos_data) and not isinstance(pos_data.get("positions"), list):
        raise HTTPException(status_code=502, detail=f"Webull position API error: {pos_data}")
    if not isinstance(pos_data, list):
        pos_data = pos_data.get("positions", []) if isinstance(pos_data, dict) else []

    snapshot = PortfolioSnapshot(
        account_id=service.account_id,
        total_market_value=float(bal_data.get("total_market_value") or 0.0),
        total_cash_balance=float(bal_data.get("total_cash_balance") or 0.0),
        total_unrealized_pnl=float(bal_data.get("total_unrealized_profit_loss") or 0.0),
        currency=bal_data.get("total_asset_currency") or "THB"
    )
    db.add(snapshot)
    db.flush()

    # 1. รวบรวม Ticker ทั้งหมดในพอร์ตออกมาก่อน
    all_symbols = [
        (p.get("ticker") or p.get("symbol") or "").strip().upper()
        for p in pos_data
        if isinstance(p, dict) and (p.get("ticker") or p.get("symbol"))
    ]

    # 2. ยิงวิเคราะห์ธีมผ่าน Gemini API / DB
    try:
        themes_map = classify_stock_theme(all_symbols, db_session=db)
    except Exception as theme_err:
        print(f"! Theme classification fallback during sync: {theme_err}")
        themes_map = {}

    # 3. นำค่าจาก themes_map ไปหยอดลงฐานข้อมูลในลูป
    for p in pos_data:
        if not isinstance(p, dict):
            continue
        sym = (p.get("ticker") or p.get("symbol") or "").strip().upper()
        if not sym:
            continue
        qty = float(p.get("quantity") or 0.0)
        last_px = float(p.get("last_price") or 0.0)

        pos_rec = PositionRecord(
            snapshot_id=snapshot.id,
            position_id=str(p.get("position_id") or ""),
            symbol=sym,
            instrument_type=p.get("instrument_type") or "EQUITY",
            quantity=qty,
            cost_price=float(p.get("cost_price") or 0.0),
            last_price=last_px,
            market_value=float(p.get("market_value") if p.get("market_value") is not None else round(qty * last_px, 2)),
            unrealized_pnl=float(p.get("unrealized_profit_loss") or 0.0),
            currency=p.get("currency") or "USD",
            investment_theme=themes_map.get(sym, "General Equity")
        )
        db.add(pos_rec)

    db.commit()
    return {
        "status": "success",
        "snapshot_id": snapshot.id,
        "positions_synced": len(all_symbols),
        "market_value": snapshot.total_market_value,
        "cash_balance": snapshot.total_cash_balance
    }

@router.post("/sync-now", dependencies=[Depends(verify_human_auth)])
def sync_portfolio_to_db(db: Session = Depends(get_db)):
    try:
        return execute_webull_portfolio_sync(db)
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Sync failed: {type(exc).__name__}: {exc}")
