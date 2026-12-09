import os
import json
import time
import uuid
import hashlib
import math
import itertools
import urllib.request
from typing import Optional, List
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from fastapi import APIRouter, HTTPException, Depends, Header, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import desc, text
import threading
import collections

_global_exec_seq = itertools.count(1)

from app.services.agent_live_orders import resolve_live_agent_decision
from app.services.agent_positions import (
    PortfolioNotFoundError,
    build_server_attribution,
    extract_order_attribution,
    get_agent_portfolio_snapshot,
    sign_order_attribution,
    strip_internal_attribution_proof,
)
from app.database import (
    SessionLocal,
    engine,
    MuseConfig,
    MusePosition,
    MuseOrder,
    MuseOrderPreview,
    MuseAlert,
    MuseAlertEvent,
    MuseNavSnapshot,
    get_muse_config,
    list_all_muse_portfolios,
    delete_muse_portfolio,
    reset_muse_paper_portfolio,
    sanitize_portfolio_slug,
    classify_stock_theme
)
from app.auth import (
    Role,
    extract_token,
    get_auth_role,
    verify_human_auth,
    verify_muse_auth,
    verify_muse_read_auth,
    verify_owner_read_or_muse_auth,
    verify_owner_read_or_muse_read_auth,
)
from app.services.beta_auth import (
    AuthPrincipal,
    BETA_AGENT_PREFIX,
    BETA_SESSION_PREFIX,
    SCOPE_AGENT_READ,
    SCOPE_BETA_USER,
    SCOPE_PAPER_EXECUTE,
    authenticate_beta_credential,
    extract_beta_credential_from_request,
)
from app.services.beta_ownership import (
    authorize_muse_portfolio_request,
    authorize_portfolio_access,
    get_all_beta_registered_portfolios,
    get_beta_owned_portfolio_set,
    get_sqlite_static_pool_lock,
    grant_beta_portfolio,
    is_static_pool_bind,
    resolve_principal_from_context,
    static_pool_guard,
)
from app.services.webull_service import WebullService
from app.services.reconciliation import reconcile_single_order, reconcile_all_pending_live_orders
from app.services.paper_fill_engine import simulate_paper_fill, validate_order_parameters, Validation, process_paper_fill_tranche
from app.services.subledger_validator import verify_legacy_fee_provenance

router = APIRouter(prefix="/api/muse", tags=["Muse Trading Desk"])

def get_db(request: Request = None):
    db = SessionLocal()
    if request is not None:
        db.info["request"] = request
    try:
        yield db
    finally:
        with static_pool_guard(engine):
            db.close()

# -------------------------------------------------------------
# Helper Functions: Market Session, Price Quotes & Token Info
# -------------------------------------------------------------
def get_webull_token_info() -> dict:
    """อ่านข้อมูลและวันหมดอายุของ Webull token จากไฟล์ conf/token.txt"""
    if os.getenv("APP_ENV", "development").lower() == "test":
        return {"connected": False, "expires_at": None, "status": "TEST"}
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    token_path = os.path.join(base_dir, "conf", "token.txt")
    if not os.path.exists(token_path):
        return {"connected": False, "expires_at": None, "status": "FILE_NOT_FOUND"}
    try:
        with open(token_path, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f.readlines() if l.strip()]
        if len(lines) >= 3:
            exp_ms = int(lines[1])
            exp_dt = datetime.fromtimestamp(exp_ms / 1000.0, timezone.utc)
            return {
                "connected": lines[2].upper() == "NORMAL" and exp_ms > (time.time() * 1000),
                "expires_at": exp_dt.isoformat(),
                "status": lines[2]
            }
    except Exception as e:
        print(f"! Error reading token.txt: {e}")
    return {"connected": False, "expires_at": None, "status": "ERROR"}

def get_market_session_info() -> dict:
    """คำนวณเซสชันของตลาดหุ้นสหรัฐฯ (ET) และแปลงเป็นเวลาไทย (ICT)"""
    tz_ny = ZoneInfo("America/New_York")
    tz_bkk = ZoneInfo("Asia/Bangkok")
    now_ny = datetime.now(tz_ny)
    now_bkk = datetime.now(tz_bkk)

    weekday = now_ny.weekday()  # 0=Monday, 4=Friday, 5=Saturday, 6=Sunday
    is_weekend = weekday >= 5

    current_minutes = now_ny.hour * 60 + now_ny.minute
    pre_start = 4 * 60         # 04:00 ET
    reg_start = 9 * 60 + 30    # 09:30 ET
    reg_end = 16 * 60          # 16:00 ET
    post_end = 20 * 60         # 20:00 ET

    if is_weekend:
        session = "CLOSED"
        is_open = False
    elif reg_start <= current_minutes < reg_end:
        session = "REGULAR"
        is_open = True
    elif pre_start <= current_minutes < reg_start:
        session = "PRE_MARKET"
        is_open = False
    elif reg_end <= current_minutes < post_end:
        session = "AFTER_HOURS"
        is_open = False
    else:
        session = "CLOSED"
        is_open = False

    return {
        "is_open": is_open,
        "session": session,
        "is_weekend": is_weekend,
        "time_ny": now_ny.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "time_bkk": now_bkk.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "regular_hours_et": "09:30 - 16:00 ET",
        "regular_hours_bkk": "20:30 - 03:00 ICT (Daylight Saving)" if now_ny.dst() else "21:30 - 04:00 ICT"
    }

_PRICE_CACHE = {}

def get_current_price(symbol: str) -> float:
    """ดึงราคาปัจจุบันของหุ้นผ่าน Yahoo Finance Chart หรือ Cache อย่างรวดเร็ว ป้องกัน Worker Threads ค้าง"""
    sym = symbol.strip().upper()
    now_epoch = time.time()
    cached = _PRICE_CACHE.get(sym)
    if cached and (now_epoch - cached["time"]) < cached.get("ttl", 60):
        return cached["price"]

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1d&interval=1m"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        # Timeout 1.5 วินาที เพื่อไม่ให้บล็อก Uvicorn Worker Thread นานจนเกิด HTTP Gateway Timeout
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode())
            res = data.get("chart", {}).get("result", [])[0]
            meta = res.get("meta", {})
            px = meta.get("regularMarketPrice")
            if not px:
                closes = [c for c in res.get("indicators", {}).get("quote", [{}])[0].get("close", []) if c is not None]
                px = closes[-1] if closes else 0.0
            if px and px > 0:
                _PRICE_CACHE[sym] = {"price": float(px), "time": now_epoch, "ttl": 60}
                return float(px)
    except Exception:
        pass

    # หากดึงไม่สำเร็จ ให้ใช้ราคาเดิมในแคช หรือแคช 0.0 ไว้ 20 วินาที เพื่อไม่ให้ยิงซ้ำจนระบบค้าง
    old_px = cached["price"] if cached else 0.0
    _PRICE_CACHE[sym] = {"price": old_px, "time": now_epoch, "ttl": 20}
    return old_px

# -------------------------------------------------------------
# Portfolio Selector Dependency (รองรับ Dynamic Sub-Portfolios ยืดหยุ่น 100%)
# -------------------------------------------------------------
SUPPORTED_MUSE_PORTFOLIOS = ("main", "playground")

def resolve_muse_portfolio(
    portfolio: Optional[str] = Query(None, description="Portfolio key (e.g. 'main', 'playground', or custom sub-portfolio)"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio")
) -> str:
    """ดึง Portfolio Selector จาก ?portfolio= หรือ Header X-Muse-Portfolio (ค่าปริยาย = 'main')"""
    raw = (portfolio or x_muse_portfolio or "").strip().lower()
    if not raw:
        return "main"
    import re
    if not re.match(r"^[a-zA-Z0-9_-]{2,50}$", raw):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid portfolio identifier '{raw}'. Portfolio names must be 2-50 alphanumeric characters, hyphens, or underscores."
        )
    return raw


def _resolve_principal(auth_role: Role, db: Session, request: Optional[Request] = None) -> AuthPrincipal:
    return resolve_principal_from_context(auth_role, request=request, db=db)


def _authorize_pf_read(
    request: Request,
    portfolio: str = Depends(resolve_muse_portfolio),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db),
) -> str:
    verified_pf, _ = authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_AGENT_READ,
        require_write=False,
        request=request,
    )
    return verified_pf


def _authorize_pf_read_muse_auth(
    request: Request,
    portfolio: str = Depends(resolve_muse_portfolio),
    auth_role: Role = Depends(verify_owner_read_or_muse_auth),
    db: Session = Depends(get_db),
) -> str:
    verified_pf, _ = authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_AGENT_READ,
        require_write=False,
        request=request,
    )
    return verified_pf


def _authorize_pf_write(
    request: Request,
    portfolio: str = Depends(resolve_muse_portfolio),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db),
) -> str:
    verified_pf, _ = authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_PAPER_EXECUTE,
        require_write=True,
        request=request,
    )
    return verified_pf


# -------------------------------------------------------------
# §1. Status, Config & Reconnect Webull
# -------------------------------------------------------------
@router.get("/status")
def get_muse_status(
    portfolio: str = Depends(_authorize_pf_read),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db),
    request: Request = None,
):
    """
    GET /api/muse/status
    คืนค่าสถานะภาพรวม โหมดการเทรด สถานะ Webull และเพดานความเสี่ยงทั้งหมด (รองรับ main และ playground)
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    if auth_role == Role.MUSE_READ or principal.is_beta or is_owner_read:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).first()
        if not cfg:
            if principal.is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")
            raise HTTPException(status_code=404, detail="Portfolio not found")
    else:
        cfg = get_muse_config(db, portfolio=portfolio)
    token_info = (
        {"connected": False, "expires_at": None, "status": "OWNER_READ_MASKED"}
        if is_owner_read
        else get_webull_token_info()
    )
    market_info = get_market_session_info()
    now_utc = datetime.now(timezone.utc)

    max_dd_val = float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0

    if portfolio != "main":
        return {
            "status": "success",
            "api_version": "1",
            "portfolio": portfolio,
            "mode": "paper",
            "account_id": f"muse_{portfolio}_paper_account",
            "trading_halted": cfg.trading_halted,
            "kill_switch_policy": "CLOSE_ONLY_BUY_BLOCKED",
            "paper_cash_usd": float(cfg.paper_cash_usd),
            "webull_connected": token_info["connected"],
            "webull_token_expires_at": token_info["expires_at"],
            "limits": {
                "portfolio": portfolio,
                "mode": "paper",
                "allocated_cash_usd": float(cfg.paper_cash_usd),
                "paper_cash_usd": float(cfg.paper_cash_usd),
                "max_positions": cfg.max_positions,
                "max_position_pct_nav": float(cfg.max_position_pct_nav),
                "max_total_invested_pct": float(cfg.max_total_invested_pct),
                "max_order_usd": float(cfg.max_order_usd),
                "max_daily_turnover_usd": float(cfg.max_daily_turnover_usd),
                "max_drawdown_pct": max_dd_val,
                "auto_drawdown_halt_enabled": max_dd_val > 0,
                "high_water_mark_usd": float(cfg.paper_high_water_mark_usd)
            },
            "server_time": now_utc.isoformat(),
            "market_session": market_info["session"],
            "market_info": market_info
        }

    return {
        "status": "success",
        "api_version": "1",
        "portfolio": "main",
        "mode": cfg.mode,
        "account_id": f"muse_{cfg.mode}_account",
        "trading_halted": cfg.trading_halted,
        "kill_switch_policy": "CLOSE_ONLY_BUY_BLOCKED",
        "live_allocated_cash_usd": float(cfg.live_allocated_cash_usd),
        "paper_cash_usd": float(cfg.paper_cash_usd),
        "webull_connected": token_info["connected"],
        "webull_token_expires_at": token_info["expires_at"],
        "limits": {
            "portfolio": "main",
            "mode": cfg.mode,
            "allocated_cash_usd": float(cfg.live_allocated_cash_usd) if cfg.mode == "live" else float(cfg.paper_cash_usd),
            "live_allocated_cash_usd": float(cfg.live_allocated_cash_usd),
            "paper_cash_usd": float(cfg.paper_cash_usd),
            "max_positions": cfg.max_positions,
            "max_position_pct_nav": float(cfg.max_position_pct_nav),
            "max_total_invested_pct": float(cfg.max_total_invested_pct),
            "max_order_usd": float(cfg.max_order_usd),
            "max_daily_turnover_usd": float(cfg.max_daily_turnover_usd),
            "max_drawdown_pct": max_dd_val,
            "auto_drawdown_halt_enabled": max_dd_val > 0,
            "high_water_mark_usd": float(cfg.live_high_water_mark_usd if cfg.mode == "live" else cfg.paper_high_water_mark_usd)
        },
        "server_time": now_utc.isoformat(),
        "market_session": market_info["session"],
        "market_info": market_info
    }

class ConfigUpdateRequest(BaseModel):
    mode: Optional[str] = None  # "paper" | "live"
    trading_halted: Optional[bool] = None
    live_allocated_cash_usd: Optional[float] = None
    paper_cash_usd: Optional[float] = None
    max_positions: Optional[int] = None
    max_position_pct_nav: Optional[float] = None
    max_total_invested_pct: Optional[float] = None
    max_order_usd: Optional[float] = None
    max_daily_turnover_usd: Optional[float] = None
    max_drawdown_pct: Optional[float] = None

@router.put("/config")
def update_muse_config(
    payload: ConfigUpdateRequest,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    PUT /api/muse/config
    อัปเดตการตั้งค่าพอร์ต Muse แยกตาม Portfolio
    * พอร์ตย่อยทั้งหมด (รวมถึง Playground) บังคับเป็นโหมด paper เท่านั้น ปฏิเสธการสลับเป็น live
    * การปรับงบเงินจริง (live_allocated_cash_usd) หรือสลับโหมด live ใน main ต้องใช้สิทธิ์ Master Human เท่านั้น
    """
    principal = _resolve_principal(auth_role, db)
    if principal.is_beta:
        if payload.mode is not None and payload.mode.strip().lower() != "paper":
            raise HTTPException(status_code=403, detail="Forbidden: Beta portfolios are strictly paper-only")
        if payload.live_allocated_cash_usd is not None and float(payload.live_allocated_cash_usd) != 0.0:
            raise HTTPException(status_code=403, detail="Forbidden: Live cash allocation is prohibited for beta portfolios")
    if portfolio != "main":
        if payload.mode is not None and payload.mode.strip().lower() != "paper":
            raise HTTPException(
                status_code=400,
                detail=f"Sub-portfolio '{portfolio}' is paper-only; switching to live mode is rejected."
            )
        if payload.live_allocated_cash_usd is not None and float(payload.live_allocated_cash_usd) != 0.0:
            raise HTTPException(
                status_code=400,
                detail=f"Sub-portfolio '{portfolio}' is paper-only; live_allocated_cash_usd is not permitted."
            )
    else:
        # พอร์ตหลัก (main): คงสิทธิ์เดิม = Master Human เท่านั้น
        # ข้อยกเว้นเดียวสำหรับ Muse token: สั่ง "หยุดตัวเอง" (trading_halted=true) ได้ แต่ห้ามปลด halt / แก้ limit / สลับ live
        if auth_role != Role.HUMAN:
            only_self_halt = (
                payload.trading_halted is True
                and all(v is None for k, v in payload.model_dump().items() if k != "trading_halted")
            )
            if not only_self_halt:
                raise HTTPException(
                    status_code=403,
                    detail="Forbidden: Master Human credentials required to modify the main portfolio config "
                           "(Muse may only self-halt main with {\"trading_halted\": true})."
                )

    cfg = get_muse_config(db, portfolio=portfolio)
    was_halted = bool(cfg.trading_halted)

    if payload.mode is not None:
        clean_mode = payload.mode.strip().lower()
        if clean_mode not in ("paper", "live"):
            raise HTTPException(status_code=400, detail="mode must be 'paper' or 'live'")
        cfg.mode = "paper" if portfolio == "playground" else clean_mode

    if portfolio == "main" and payload.live_allocated_cash_usd is not None:
        old_live_cash = float(cfg.live_allocated_cash_usd or 0.0)
        new_live_cash = float(payload.live_allocated_cash_usd)
        cash_delta = new_live_cash - old_live_cash
        cfg.live_allocated_cash_usd = new_live_cash
        # ปรับ High-Water Mark ตามการเติม/ถอนเงินสดของเจ้าของพอร์ต เพื่อไม่ให้เกิด False Drawdown Halt
        live_mv = sum(
            float(p.market_value or 0.0)
            for p in db.query(MusePosition).filter(
                MusePosition.portfolio == portfolio,
                MusePosition.mode == "live",
                MusePosition.quantity > 0
            ).all()
        )
        new_live_nav = round(new_live_cash + live_mv, 2)
        old_hwm = float(cfg.live_high_water_mark_usd or 0.0)
        cfg.live_high_water_mark_usd = round(max(new_live_nav, old_hwm + cash_delta), 2) if old_hwm > 0 else new_live_nav

    if payload.paper_cash_usd is not None:
        old_paper_cash = float(cfg.paper_cash_usd or 0.0)
        new_paper_cash = float(payload.paper_cash_usd)
        cash_delta = new_paper_cash - old_paper_cash
        cfg.paper_cash_usd = new_paper_cash
        paper_mv = sum(
            float(p.market_value or 0.0)
            for p in db.query(MusePosition).filter(
                MusePosition.portfolio == portfolio,
                MusePosition.mode == "paper",
                MusePosition.quantity > 0
            ).all()
        )
        new_paper_nav = round(new_paper_cash + paper_mv, 2)
        old_hwm = float(cfg.paper_high_water_mark_usd or 10000.0)
        cfg.paper_high_water_mark_usd = round(max(new_paper_nav, old_hwm + cash_delta), 2)

    if payload.trading_halted is not None:
        cfg.trading_halted = payload.trading_halted
        # หากปลดล็อก Kill Switch (True -> False) ให้ Rebase HWM ลงมาที่ NAV ปัจจุบัน เพื่อไม่ให้ล็อกซ้ำทันที
        if was_halted and payload.trading_halted is False:
            active_mode = cfg.mode
            active_cash = float(cfg.live_allocated_cash_usd) if active_mode == "live" else float(cfg.paper_cash_usd)
            active_mv = sum(
                float(p.market_value or 0.0)
                for p in db.query(MusePosition).filter(
                    MusePosition.portfolio == portfolio,
                    MusePosition.mode == active_mode,
                    MusePosition.quantity > 0
                ).all()
            )
            rebased_nav = round(active_cash + active_mv, 2)
            if active_mode == "live":
                cfg.live_high_water_mark_usd = rebased_nav
            else:
                cfg.paper_high_water_mark_usd = rebased_nav

    if payload.max_positions is not None:
        cfg.max_positions = payload.max_positions
    if payload.max_position_pct_nav is not None:
        cfg.max_position_pct_nav = payload.max_position_pct_nav
    if payload.max_total_invested_pct is not None:
        cfg.max_total_invested_pct = payload.max_total_invested_pct
    if payload.max_order_usd is not None:
        cfg.max_order_usd = payload.max_order_usd
    if payload.max_daily_turnover_usd is not None:
        cfg.max_daily_turnover_usd = payload.max_daily_turnover_usd
    if payload.max_drawdown_pct is not None:
        cfg.max_drawdown_pct = payload.max_drawdown_pct

    cfg.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(cfg)

    cfg_resp = {
        "portfolio": portfolio,
        "mode": cfg.mode,
        "trading_halted": cfg.trading_halted,
        "paper_cash_usd": float(cfg.paper_cash_usd),
        "max_positions": cfg.max_positions,
        "max_position_pct_nav": float(cfg.max_position_pct_nav),
        "max_total_invested_pct": float(cfg.max_total_invested_pct),
        "max_order_usd": float(cfg.max_order_usd),
        "max_daily_turnover_usd": float(cfg.max_daily_turnover_usd),
        "max_drawdown_pct": float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0,
        "auto_drawdown_halt_enabled": (float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0) > 0,
        "paper_high_water_mark_usd": float(cfg.paper_high_water_mark_usd or 10000.0),
    }
    if portfolio == "main":
        cfg_resp["live_allocated_cash_usd"] = float(cfg.live_allocated_cash_usd)
        cfg_resp["live_high_water_mark_usd"] = float(cfg.live_high_water_mark_usd or 0.0)

    return {"status": "success", "message": "Muse configuration updated successfully", "config": cfg_resp}

@router.post("/reconnect-webull")
def reconnect_webull(
    auth_role: Role = Depends(verify_human_auth)
):
    """
    POST /api/muse/reconnect-webull (Master Human only)
    รีเฟรชการเชื่อมต่อ Webull และตรวจสอบวันหมดอายุของโทเคน
    """
    try:
        service = WebullService()
        token_info = get_webull_token_info()
        return {
            "status": "success",
            "connected": token_info["connected"],
            "account_id": service.account_id,
            "token_expires_at": token_info["expires_at"]
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Webull reconnection failed: {e}")

# -------------------------------------------------------------
# §2A. Calendar, Portfolio, Recon & Orders
# -------------------------------------------------------------
@router.get("/calendar")
def get_muse_calendar(
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth)
):
    """
    GET /api/muse/calendar
    ข้อมูลปฏิทินตลาดสหรัฐฯ แปลงเวลา ET เป็นเวลาไทย (ICT)
    """
    info = get_market_session_info()
    return {
        "status": "success",
        **info
    }

@router.get("/portfolio")
def get_muse_portfolio(
    portfolio: str = Depends(_authorize_pf_read_muse_auth),
    auth_role: Role = Depends(verify_owner_read_or_muse_auth),
    db: Session = Depends(get_db),
    request: Request = None,
):
    """
    GET /api/muse/portfolio
    ข้อมูลพอร์ตโฟลิโอเฉพาะของ Muse (ตัวเลข JSON ล้วน cash, nav, positions[])
    แยกตาม portfolio ('main' หรือ 'playground') และแยกโหมด paper / live เด็ดขาด
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    can_write = (not is_owner_read) and ((not principal.is_beta) or principal.has_scope(SCOPE_PAPER_EXECUTE))
    try:
        return get_agent_portfolio_snapshot(
            db=db,
            portfolio=portfolio,
            price_lookup=None if is_owner_read else get_current_price,
            legacy_compatible=True,
            allow_write=can_write,
        )
    except PortfolioNotFoundError:
        if principal.is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")
        raise HTTPException(status_code=404, detail="Portfolio not found")

@router.get("/recon")
def get_muse_recon(
    request: Request,
    portfolio: Optional[str] = Query(None, description="Portfolio selector: 'main' (default), 'playground', or 'all'"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
    auth_role: Role = Depends(verify_owner_read_or_muse_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/recon
    คืนสถานะรวม (Status + Portfolio + Open Orders + Triggered Alerts)
    - ไม่ส่ง selector -> คืนของ main เหมือนเดิมทุกประการ
    - ส่ง ?portfolio=playground หรือ X-Muse-Portfolio: playground -> คืนของ playground ในโครงสร้างเดียวกัน
    - ส่ง ?portfolio=all -> คืนทุกพอร์ตในระบบในก้อนเดียว
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    raw = (portfolio or x_muse_portfolio or "").strip().lower()
    if raw == "all":
        if principal.is_beta:
            if not principal.has_scope(SCOPE_AGENT_READ):
                raise HTTPException(status_code=403, detail="Forbidden: Credential lacks required scope 'agent_read'")
            all_pfs = get_beta_owned_portfolio_set(db, principal.user_id, active_only=True)
        else:
            all_pfs = list_all_muse_portfolios(db)
            if not principal.is_legacy_human:
                beta_pfs = get_all_beta_registered_portfolios(db)
                all_pfs = [p for p in all_pfs if p not in beta_pfs]
            if is_owner_read:
                existing_pfs = {r[0] for r in db.query(MuseConfig.portfolio).all()}
                all_pfs = [p for p in all_pfs if p in existing_pfs]
        return {
            "status": "success",
            "api_version": "1",
            "portfolios": {
                p: _build_single_recon_block(db, p, auth_role, request=request) for p in all_pfs
            }
        }
    pf = resolve_muse_portfolio(portfolio=portfolio, x_muse_portfolio=x_muse_portfolio)
    pf, _ = authorize_muse_portfolio_request(
        db,
        pf,
        auth_role,
        required_scope=SCOPE_AGENT_READ,
        require_write=False,
        request=request,
    )
    return _build_single_recon_block(db, pf, auth_role, request=request)

def _build_single_recon_block(
    db: Session,
    pf: str,
    auth_role: Role,
    request: Optional[Request] = None,
) -> dict:
    status_block = get_muse_status(portfolio=pf, auth_role=auth_role, db=db, request=request)
    portfolio_block = get_muse_portfolio(portfolio=pf, auth_role=auth_role, db=db, request=request)
    open_orders_block = get_muse_orders(status_filter="open", request=request, portfolio=pf, auth_role=auth_role, db=db)
    events = db.query(MuseAlertEvent).filter(
        MuseAlertEvent.portfolio == pf,
        MuseAlertEvent.acknowledged == False
    ).order_by(desc(MuseAlertEvent.triggered_at)).limit(50).all()
    alerts_triggered = [{
        "id": e.id,
        "event_id": e.id,
        "alert_id": e.alert_id,
        "portfolio": getattr(e, "portfolio", pf) or pf,
        "symbol": e.symbol,
        "condition": e.condition,
        "target_price": float(e.target_price),
        "price_at_trigger": float(e.price_at_trigger),
        "triggered_price": float(e.price_at_trigger),
        "triggered_at": e.triggered_at.isoformat() if e.triggered_at else None,
        "acknowledged": e.acknowledged
    } for e in events]

    out = {
        "status": "success",
        "api_version": "1",
        "mode": status_block["mode"],
        "account_id": portfolio_block["account_id"],
        "trading_halted": status_block["trading_halted"],
        "kill_switch_policy": status_block["kill_switch_policy"],
        "webull_connected": status_block["webull_connected"],
        "webull_token_expires_at": status_block["webull_token_expires_at"],
        "market_session": status_block["market_session"],
        "market_info": status_block["market_info"],
        "limits": status_block["limits"],
        "portfolio": portfolio_block,
        "open_orders": open_orders_block["orders"],
        "alerts_triggered": alerts_triggered,
        "server_time": status_block["server_time"]
    }
    if pf == "playground":
        out["portfolio_key"] = "playground"
    elif pf != "main":
        out["portfolio_key"] = pf
    return out

# -------------------------------------------------------------
# §2B. Sub-Portfolio Management APIs (Dynamic Sub-Ledgers)
# -------------------------------------------------------------
class CreatePortfolioRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=50, description="Unique portfolio slug (a-z, 0-9, _, -)")
    initial_cash_usd: float = Field(10000.0, ge=100.0, le=10000000.0)
    max_positions: int = Field(10, ge=1, le=50)
    max_order_usd: float = Field(500.0, ge=10.0, le=100000.0)
    max_drawdown_pct: float = Field(0.0, ge=0.0, le=100.0)

@router.get("/portfolios")
@router.get("/subportfolios")
def list_muse_portfolios(
    request: Request,
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/portfolios (and alias GET /api/muse/subportfolios)
    คืนค่ารายการ Sub-portfolios ตามสิทธิ์ของ Principal ที่ยืนยันตัวตนแล้ว
    (Owner Google Read, Machine Token, หรือ Beta Tenant ที่ยืนยันแล้วเท่านั้น)
    """
    principal = _resolve_principal(auth_role, db, request=request)
    if principal.is_beta:
        if not (principal.has_scope(SCOPE_AGENT_READ) or principal.has_scope(SCOPE_BETA_USER)):
            raise HTTPException(status_code=403, detail="Forbidden: Credential lacks 'agent_read' scope")
        names = get_beta_owned_portfolio_set(db, principal.user_id, active_only=True)
    else:
        beta_registered = get_all_beta_registered_portfolios(db)
        names = [p for p in list_all_muse_portfolios(db) if p not in beta_registered]

    result = []
    for pf in names:
        if pf == "main" and getattr(request.state, "playground_api", False):
            continue
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
        if cfg is None:
            continue
        mode = "paper" if pf != "main" else cfg.mode
        cash = float(cfg.live_allocated_cash_usd) if mode == "live" else float(cfg.paper_cash_usd)

        pos_records = db.query(MusePosition).filter(
            MusePosition.portfolio == pf,
            MusePosition.mode == mode,
            MusePosition.quantity > 0
        ).all()
        mv = sum(float(p.quantity) * float(p.last_price or p.avg_cost or 0.0) for p in pos_records)
        nav = round(cash + mv, 2)
        hwm = float(cfg.live_high_water_mark_usd if mode == "live" else cfg.paper_high_water_mark_usd or 10000.0)
        dd = round(((hwm - nav) / hwm) * 100, 2) if hwm > 0 and nav > 0 else 0.0

        result.append({
            "name": pf,
            "label": "Muse Main" if pf == "main" else ("Muse Playground" if pf == "playground" else f"Sub-Portfolio ({pf})"),
            "mode": mode,
            "cash_usd": round(cash, 2),
            "nav_usd": nav,
            "positions_count": len(pos_records),
            "trading_halted": bool(cfg.trading_halted),
            "high_water_mark_usd": hwm,
            "drawdown_pct": dd,
            "is_system": pf in ("main", "playground")
        })
    return {"status": "success", "count": len(result), "portfolios": result}

@router.post("/portfolios")
@router.post("/subportfolios")
def create_muse_portfolio(
    payload: CreatePortfolioRequest,
    request: Request,
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/portfolios
    สร้าง Sub-Portfolio ใหม่สำหรับ Muse Agent พร้อมกำหนดงบเงินสดจำลองและวงเงินความเสี่ยง
    """
    principal = _resolve_principal(auth_role, db, request=request)
    if principal.is_beta:
        if not principal.has_scope(SCOPE_BETA_USER):
            raise HTTPException(
                status_code=403,
                detail="Forbidden: Interactive beta user session required to provision new paper portfolios",
            )
        owned_count = len(get_beta_owned_portfolio_set(db, principal.user_id, active_only=True))
        if owned_count >= 5:
            raise HTTPException(
                status_code=403,
                detail="Forbidden: Closed-beta per-user portfolio quota (5) reached",
            )
        client_ip = request.client.host if getattr(request, "client", None) else None
        created = grant_beta_portfolio(
            db,
            user_id=principal.user_id,
            portfolio=payload.name,
            initial_cash_usd=payload.initial_cash_usd,
            max_positions=payload.max_positions,
            max_order_usd=payload.max_order_usd,
            max_drawdown_pct=payload.max_drawdown_pct,
            is_starter=False,
            actor_type="BETA_USER",
            client_ip=client_ip,
            commit=True,
        )
        return {
            "status": "success",
            "message": f"Sub-portfolio '{created['portfolio']}' created successfully",
            "portfolio": {
                "name": created["portfolio"],
                "mode": "paper",
                "paper_cash_usd": created["paper_cash_usd"],
                "max_positions": created["max_positions"],
                "max_order_usd": created["max_order_usd"],
                "max_drawdown_pct": created["max_drawdown_pct"],
            },
        }

    import re
    cleaned_name = payload.name.strip().lower()
    if not re.match(r"^[a-zA-Z0-9_-]{2,50}$", cleaned_name):
        raise HTTPException(
            status_code=400,
            detail="Portfolio name must be 2-50 characters using only letters, numbers, hyphens, or underscores."
        )
    if cleaned_name in ("main", "playground"):
        raise HTTPException(status_code=400, detail=f"Cannot recreate system portfolio '{cleaned_name}'")
    if cleaned_name in get_all_beta_registered_portfolios(db):
        raise HTTPException(status_code=403, detail=f"Portfolio '{cleaned_name}' is owned by a beta tenant")

    existing = db.query(MuseConfig).filter(MuseConfig.portfolio == cleaned_name).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Portfolio '{cleaned_name}' already exists")

    cfg = MuseConfig(
        portfolio=cleaned_name,
        mode="paper",
        trading_halted=False,
        paper_cash_usd=payload.initial_cash_usd,
        live_allocated_cash_usd=0.00,
        max_positions=payload.max_positions,
        max_position_pct_nav=round(100.0 / payload.max_positions * 1.2, 2) if payload.max_positions > 0 else 12.0,
        max_total_invested_pct=100.00,
        max_order_usd=payload.max_order_usd,
        max_daily_turnover_usd=payload.max_order_usd * 4,
        max_drawdown_pct=payload.max_drawdown_pct,
        paper_high_water_mark_usd=payload.initial_cash_usd,
        live_high_water_mark_usd=0.00
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)

    return {
        "status": "success",
        "message": f"Sub-portfolio '{cleaned_name}' created successfully",
        "portfolio": {
            "name": cfg.portfolio,
            "mode": cfg.mode,
            "paper_cash_usd": float(cfg.paper_cash_usd),
            "max_positions": cfg.max_positions,
            "max_order_usd": float(cfg.max_order_usd),
            "max_drawdown_pct": float(cfg.max_drawdown_pct)
        }
    }

@router.delete("/portfolios/{portfolio_name}")
@router.delete("/subportfolios/{portfolio_name}")
def delete_sub_portfolio(
    portfolio_name: str,
    request: Request = None,
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db)
):
    """
    DELETE /api/muse/portfolios/{portfolio_name} (and alias DELETE /api/muse/subportfolios/{portfolio_name})
    ลบ Sub-Portfolio แบบกำหนดเองและล้างข้อมูล Sub-ledger ทั้งหมดของพอร์ตนี้
    """
    clean_pf = portfolio_name.strip().lower()
    if clean_pf in ("main", "playground"):
        raise HTTPException(status_code=400, detail="Cannot delete default system portfolios ('main' or 'playground')")

    principal = _resolve_principal(auth_role, db, request=request)
    if not principal.is_legacy_human and clean_pf in get_all_beta_registered_portfolios(db):
        raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")

    existing = db.query(MuseConfig).filter(MuseConfig.portfolio == clean_pf).first()
    if not existing:
        raise HTTPException(status_code=404, detail=f"Portfolio '{clean_pf}' not found")

    from app.beta_database import BetaJobRun, BetaPortfolioGrant, beta_tables_exist
    if beta_tables_exist(db):
        db.query(BetaJobRun).filter(BetaJobRun.portfolio == clean_pf).delete(synchronize_session=False)
        db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.portfolio == clean_pf).delete(synchronize_session=False)

    delete_muse_portfolio(db, clean_pf)
    return {"status": "success", "message": f"Portfolio '{clean_pf}' and all related records deleted"}

@router.post("/portfolios/{portfolio_name}/reset")
@router.post("/subportfolios/{portfolio_name}/reset")
def reset_sub_portfolio(
    portfolio_name: str,
    request: Request,
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/portfolios/{portfolio_name}/reset (and alias POST /api/muse/subportfolios/{portfolio_name}/reset)
    รีเซ็ตพอร์ตโฟลิโอกลับสู่ยอดเงินสดเริ่มต้น ล้างรายการ Position และ Order
    """
    clean_pf, _ = authorize_muse_portfolio_request(
        db,
        portfolio_name,
        auth_role,
        required_scope=SCOPE_PAPER_EXECUTE,
        require_write=True,
        request=request,
    )
    cfg = get_muse_config(db, portfolio=clean_pf)
    if cfg.mode == "live" and clean_pf == "main":
        raise HTTPException(status_code=400, detail="Cannot reset main live portfolio")

    reset_muse_paper_portfolio(db, clean_pf, initial_cash=10000.00)
    return {"status": "success", "message": f"Portfolio '{clean_pf}' reset to $10,000.00 paper cash"}

def record_muse_nav_snapshot(db: Session, mode: str, force: bool = False, portfolio: str = "main") -> Optional[MuseNavSnapshot]:
    """
    บันทึก Snapshot ของ NAV, ยอดเงินสด, มูลค่าหุ้น, Drawdown และ High-Water Mark ลงฐานข้อมูล
    แยกตาม portfolio ('main' หรือ 'playground')
    """
    pf = (portfolio or "main").strip().lower()
    cfg = get_muse_config(db, portfolio=pf)
    actual_mode = "paper" if pf != "main" else mode
    cash = float(cfg.live_allocated_cash_usd) if actual_mode == "live" else float(cfg.paper_cash_usd)
    positions = db.query(MusePosition).filter(
        MusePosition.portfolio == pf,
        MusePosition.mode == actual_mode,
        MusePosition.quantity > 0
    ).all()
    mv_sum = sum(float(p.quantity) * (get_current_price(p.symbol) or float(p.last_price) or float(p.avg_cost)) for p in positions)
    unrealized_sum = sum(float(p.unrealized_pnl or 0.0) for p in positions)
    total_nav = round(cash + mv_sum, 2)

    # Track High-Water Mark
    if actual_mode == "live":
        hwm = float(cfg.live_high_water_mark_usd or 0.0)
        if total_nav > hwm:
            hwm = total_nav
            cfg.live_high_water_mark_usd = hwm
    else:
        hwm = float(cfg.paper_high_water_mark_usd or 10000.0)
        if total_nav > hwm:
            hwm = total_nav
            cfg.paper_high_water_mark_usd = hwm

    if hwm > 0 and total_nav > 0:
        dd_pct = round(((hwm - total_nav) / hwm) * 100, 2)
    else:
        dd_pct = 0.0

    # Auto Max-Drawdown Kill Switch evaluation (เฉพาะเมื่อ max_drawdown_pct > 0 และ total_nav > 0)
    max_dd_limit = float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0
    if max_dd_limit > 0 and dd_pct >= max_dd_limit and not cfg.trading_halted and total_nav > 0:
        cfg.trading_halted = True
        ev = MuseAlertEvent(
            portfolio=pf,
            symbol="PORTFOLIO_NAV",
            condition="DRAWDOWN_BREACH",
            target_price=max_dd_limit,
            price_at_trigger=dd_pct,
            triggered_at=datetime.now(timezone.utc),
            acknowledged=False
        )
        db.add(ev)
        print(f"[MUSE AUTO-KILL-SWITCH] ({pf}) Drawdown {dd_pct}% >= limit {max_dd_limit}%. Trading halted!")

    now_utc = datetime.now(timezone.utc)
    if not force:
        latest = db.query(MuseNavSnapshot).filter(
            MuseNavSnapshot.portfolio == pf,
            MuseNavSnapshot.mode == actual_mode
        ).order_by(desc(MuseNavSnapshot.created_at)).first()
        if latest:
            diff_sec = (now_utc - (latest.created_at if latest.created_at.tzinfo else latest.created_at.replace(tzinfo=timezone.utc))).total_seconds()
            if diff_sec < 3600:
                db.commit()
                return latest

    snapshot = MuseNavSnapshot(
        portfolio=pf,
        mode=actual_mode,
        cash_usd=cash,
        positions_market_value=mv_sum,
        total_nav_usd=total_nav,
        unrealized_pnl_usd=unrealized_sum,
        high_water_mark_usd=hwm,
        drawdown_pct=dd_pct,
        positions_count=len(positions),
        created_at=now_utc
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot

@router.get("/equity-curve")
def get_muse_equity_curve(
    days: int = Query(30, ge=1, le=365),
    request: Request = None,
    portfolio: str = Depends(_authorize_pf_read),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/equity-curve?days=30
    ดึงประวัติ Historical NAV Snapshots และ Drawdown Curve สำหรับพล็อต Equity Curve (แยกตาม portfolio)
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    if auth_role == Role.MUSE_READ or principal.is_beta or is_owner_read:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).first()
        if not cfg:
            if principal.is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")
            raise HTTPException(status_code=404, detail="Portfolio not found")
    else:
        cfg = get_muse_config(db, portfolio=portfolio)
    mode = "paper" if portfolio != "main" else cfg.mode

    # Ensure at least one current snapshot exists (write-free for read-only / beta / owner_google_read GET)
    can_record = (auth_role != Role.MUSE_READ) and (not principal.is_beta) and (not is_owner_read)
    if can_record:
        record_muse_nav_snapshot(db, mode, force=False, portfolio=portfolio)

    since = datetime.now(timezone.utc) - timedelta(days=days)
    snapshots = db.query(MuseNavSnapshot).filter(
        MuseNavSnapshot.portfolio == portfolio,
        MuseNavSnapshot.mode == mode,
        MuseNavSnapshot.created_at >= since
    ).order_by(MuseNavSnapshot.created_at.asc()).all()

    if not snapshots and can_record:
        snap = record_muse_nav_snapshot(db, mode, force=True, portfolio=portfolio)
        snapshots = [snap] if snap else []

    hwm = float(cfg.live_high_water_mark_usd if mode == "live" else cfg.paper_high_water_mark_usd)
    current_nav = float(snapshots[-1].total_nav_usd) if snapshots else (float(cfg.live_allocated_cash_usd) if mode == "live" else float(cfg.paper_cash_usd))
    curr_dd = round(((hwm - current_nav) / hwm) * 100, 2) if hwm > 0 else 0.0

    items = []
    for s in snapshots:
        items.append({
            "timestamp": s.created_at.isoformat() if s.created_at else None,
            "nav": float(s.total_nav_usd),
            "cash": float(s.cash_usd),
            "market_value": float(s.positions_market_value),
            "unrealized_pnl": float(s.unrealized_pnl_usd),
            "high_water_mark": float(s.high_water_mark_usd),
            "drawdown_pct": float(s.drawdown_pct),
            "positions_count": s.positions_count
        })

    max_dd_val = float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0
    out = {
        "status": "success",
        "mode": mode,
        "high_water_mark_usd": hwm,
        "current_nav_usd": current_nav,
        "current_drawdown_pct": curr_dd,
        "max_drawdown_limit_pct": max_dd_val,
        "auto_drawdown_halt_enabled": max_dd_val > 0,
        "trading_halted": cfg.trading_halted,
        "kill_switch_policy": "CLOSE_ONLY_BUY_BLOCKED",
        "snapshots_count": len(items),
        "equity_curve": items
    }
    if portfolio == "playground":
        out["portfolio"] = "playground"
    return out

@router.get("/orders")
def get_muse_orders(
    status_filter: Optional[str] = Query(None, alias="status"),
    request: Request = None,
    portfolio: str = Depends(_authorize_pf_read_muse_auth),
    auth_role: Role = Depends(verify_owner_read_or_muse_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/orders?status=open|history
    ดึงรายการ Order ของ Muse ในโหมดและ Portfolio ปัจจุบัน
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    if principal.is_beta or is_owner_read:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).first()
        if not cfg:
            if principal.is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")
            raise HTTPException(status_code=404, detail="Portfolio not found")
        mode = "paper" if portfolio != "main" else cfg.mode
    else:
        cfg = get_muse_config(db, portfolio=portfolio)
        mode = "paper" if portfolio != "main" else cfg.mode
    q = db.query(MuseOrder).filter(
        MuseOrder.portfolio == portfolio,
        MuseOrder.mode == mode
    )

    if status_filter:
        s_lower = status_filter.lower().strip()
        if s_lower == "open":
            q = q.filter(MuseOrder.status.in_(["PENDING", "SUBMITTED", "PARTIAL"]))
        elif s_lower == "history":
            q = q.filter(MuseOrder.status.in_(["FILLED", "CANCELLED", "REJECTED"]))
        else:
            q = q.filter(MuseOrder.status == status_filter.upper())

    orders = q.order_by(desc(MuseOrder.created_at)).limit(100).all()

    items = []
    for o in orders:
        parsed_snap = json.loads(o.signal_snapshot) if o.signal_snapshot else None
        items.append({
            "client_order_id": o.client_order_id,
            "broker_order_id": o.broker_order_id,
            "symbol": o.symbol,
            "side": o.side,
            "qty": float(o.quantity),
            "type": o.order_type,
            "limit_price": float(o.limit_price) if o.limit_price else None,
            "status": o.status,
            "filled_qty": float(o.filled_qty),
            "avg_fill_price": float(o.avg_fill_price) if o.avg_fill_price else None,
            "reason": o.reason,
            "signal_snapshot": strip_internal_attribution_proof(parsed_snap),
            "agent_attribution": extract_order_attribution(o, parsed_snap=parsed_snap).model_dump(),
            "created_at": o.created_at.isoformat() if o.created_at else None
        })

    out = {
        "status": "success",
        "mode": mode,
        "count": len(items),
        "orders": items
    }
    if portfolio == "playground":
        out["portfolio"] = "playground"
    return out

# -------------------------------------------------------------
# §3. Order Execution & Risk Preview (with Single-Use preview_id Capability Token)
# -------------------------------------------------------------
def _compute_preview_hash(
    mode: str,
    client_order_id: str,
    symbol: str,
    side: str,
    qty: float,
    order_type: str,
    limit_price: Optional[float],
    portfolio: str = "main",
    approved_agent_decision: Optional[dict[str, str]] = None,
) -> str:
    """คำนวณ SHA-256 Hash ของพารามิเตอร์คำสั่งซื้อขายและ Portfolio เพื่อผูก preview_id กับการส่งคำสั่งจริง"""
    pf = (portfolio or "main").strip().lower()
    m = (mode or "paper").strip().lower()
    cid = (client_order_id or "").strip()
    sym = (symbol or "").strip().upper()
    s = (side or "").strip().upper()
    q_str = f"{round(float(qty), 6):.6f}"
    ot = (order_type or "LIMIT").strip().upper()
    lp_str = f"{round(float(limit_price), 4):.4f}" if (ot == "LIMIT" and limit_price is not None) else "NONE"
    canonical = f"{pf}|{m}|{cid}|{sym}|{s}|{q_str}|{ot}|{lp_str}"
    if approved_agent_decision is not None:
        canonical += "|" + json.dumps(approved_agent_decision, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _reject_order_400(reasons: List[str], message: str = "Order rejected by server risk limits"):
    """ส่ง HTTP 400 Bad Request พร้อม reasons[] ในรูปแบบมาตรฐานเดียวกับ Risk Engine"""
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"message": message, "reasons": reasons, "violations": reasons}
    )


class OrderPreviewRequest(BaseModel):
    client_order_id: str = Field(..., min_length=1, description="Mandatory Idempotency Key (must match subsequent POST /orders)")
    symbol: str
    side: str = Field(..., description="BUY or SELL")
    qty: float = Field(..., gt=0)
    order_type: Optional[str] = Field(None, description="LIMIT or MARKET")
    type: Optional[str] = Field(None, description="Alias for order_type")
    limit_price: Optional[float] = None
    price: Optional[float] = Field(None, description="Alias for limit_price")
    reason: Optional[str] = None
    agent_decision_id: Optional[str] = Field(None, max_length=128, description="Muse proposal selected by the owner for a main LIVE order")

    def resolved_order_type(self) -> str:
        return (self.order_type or self.type or "LIMIT").strip().upper()

    def resolved_limit_price(self) -> Optional[float]:
        return self.limit_price if self.limit_price is not None else self.price


def _evaluate_order_risk(
    db: Session,
    cfg: MuseConfig,
    sym: str,
    side: str,
    qty: float,
    ord_type: str,
    lim_px: Optional[float],
    portfolio: str = "main",
    *,
    market_price_override: Optional[float] = None,
    use_stored_position_prices: bool = False,
    commit_on_halt: bool = True,
) -> dict:
    """ประเมินกฎความเสี่ยงทั้งหมด (ใช้ร่วมกันทั้งใน /orders/preview, /orders และ durable jobs) — แยกตาม portfolio"""
    pf = (portfolio or "main").strip().lower()
    if pf == "playground" and cfg.mode != "paper":
        cfg.mode = "paper"  # Playground is paper-only by construction
    if side not in ("BUY", "SELL"):
        raise HTTPException(status_code=400, detail="side must be BUY or SELL")

    if market_price_override is not None and math.isfinite(float(market_price_override)) and float(market_price_override) > 0:
        curr_px = float(market_price_override)
    else:
        curr_px = get_current_price(sym)
        if curr_px <= 0 and lim_px:
            curr_px = float(lim_px)
        if curr_px <= 0:
            curr_px = 100.0  # Safe fallback estimate

    target_px = float(lim_px) if (ord_type == "LIMIT" and lim_px and lim_px > 0) else curr_px
    est_val = round(qty * target_px, 2)
    est_fee = round(max(0.20, qty * 0.005), 2)  # Estimate US broker transaction fee

    cash = float(cfg.live_allocated_cash_usd) if cfg.mode == "live" else float(cfg.paper_cash_usd)
    positions = db.query(MusePosition).filter(
        MusePosition.portfolio == pf,
        MusePosition.mode == cfg.mode,
        MusePosition.quantity > 1e-6
    ).all()
    mv_sum = sum(
        float(p.quantity)
        * (
            (curr_px if p.symbol == sym else (float(p.last_price) or float(p.avg_cost)))
            if use_stored_position_prices
            else (get_current_price(p.symbol) or float(p.last_price) or float(p.avg_cost))
        )
        for p in positions
    )
    current_nav = cash + mv_sum
    if current_nav <= 0:
        current_nav = cash if cash > 0 else 1000.0

    reasons = []
    passed = True

    # 0. Auto Max-Drawdown evaluation (auto-trigger when drawdown breaches limit)
    max_dd_limit = float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0
    hwm = float(cfg.paper_high_water_mark_usd) if cfg.mode == "paper" else float(cfg.live_high_water_mark_usd)
    if max_dd_limit > 0 and hwm > 0 and current_nav > 0:
        dd_pct = round(((hwm - current_nav) / hwm) * 100, 2)
        if dd_pct >= max_dd_limit and not cfg.trading_halted:
            cfg.trading_halted = True
            ev = MuseAlertEvent(
                portfolio=pf,
                symbol="PORTFOLIO_NAV",
                condition="DRAWDOWN_BREACH",
                target_price=max_dd_limit,
                price_at_trigger=dd_pct,
                triggered_at=datetime.now(timezone.utc),
                acknowledged=False
            )
            db.add(ev)
            if commit_on_halt:
                try:
                    db.commit()
                except Exception:
                    db.rollback()
                    try:
                        fresh_cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
                        if fresh_cfg:
                            fresh_cfg.trading_halted = True
                            db.commit()
                    except Exception:
                        db.rollback()
            else:
                db.flush()

    # 0B. Price Band and input parameter validation (fat-finger protection, 20% price band)
    try:
        validate_order_parameters(
            quantity=qty,
            limit_price=target_px if ord_type == "LIMIT" else None,
            market_price=curr_px,
            order_type=ord_type,
            max_band_pct=0.20,
            side=side
        )
    except Validation as e:
        passed = False
        reasons.append(f"PRICE_BAND_EXCEEDED: {e}")

    # 1. Kill Switch Check (CLOSE_ONLY_BUY_BLOCKED: บล็อกเฉพาะ BUY ส่วน SELL ผ่านได้ 100%)
    if cfg.trading_halted and side == "BUY":
        passed = False
        reasons.append("TRADING_HALTED: Server kill switch is active, BUY orders rejected")

    # 2. Cash balance check for BUY
    if side == "BUY" and round(est_val + est_fee, 2) > round(cash, 2):
        passed = False
        reasons.append(f"INSUFFICIENT_CASH: Order cost ${est_val + est_fee:.2f} (incl. fee) exceeds available cash ${cash:.2f}")

    # 3. Existing position & Max positions check (Variant B = 10 positions max)
    existing_pos = db.query(MusePosition).filter(
        MusePosition.portfolio == pf,
        MusePosition.mode == cfg.mode,
        MusePosition.symbol == sym,
        MusePosition.quantity > 1e-6
    ).first()

    if side == "BUY" and not existing_pos:
        if len(positions) >= cfg.max_positions:
            passed = False
            reasons.append(f"MAX_POSITIONS_REACHED: Currently holding {len(positions)}/{cfg.max_positions} positions")

    # 4. Max % NAV per position check
    if side == "BUY":
        existing_val = float(existing_pos.quantity) * curr_px if existing_pos else 0.0
        post_pos_val = existing_val + est_val
        post_pct = round((post_pos_val / current_nav) * 100, 2)
        if post_pct > float(cfg.max_position_pct_nav):
            passed = False
            reasons.append(f"MAX_POSITION_PCT_EXCEEDED: Post-trade position {post_pct}% exceeds limit {cfg.max_position_pct_nav}%")
    else:
        post_pct = 0.0

    # 5. Sell quantity check (floating-point safe)
    if side == "SELL":
        curr_holding = float(existing_pos.quantity) if existing_pos else 0.0
        if (qty - curr_holding) > 1e-6:
            passed = False
            reasons.append(f"INSUFFICIENT_POSITION: Selling {qty} shares but only holding {curr_holding:.4f}")

    # 6. Max single order USD check
    if est_val > float(cfg.max_order_usd):
        passed = False
        reasons.append(f"ORDER_SIZE_EXCEEDED: Order value ${est_val} exceeds max order limit ${cfg.max_order_usd}")

    # 7. Max daily turnover USD check
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today_orders = db.query(MuseOrder).filter(
        MuseOrder.portfolio == pf,
        MuseOrder.mode == cfg.mode,
        MuseOrder.status.in_(["FILLED", "SUBMITTED"]),
        MuseOrder.created_at >= today_start
    ).all()
    today_turnover = sum(
        float(o.quantity) * float(o.avg_fill_price or o.limit_price or 0.0)
        for o in today_orders
    )
    if round(today_turnover + est_val, 2) > float(cfg.max_daily_turnover_usd):
        passed = False
        reasons.append(
            f"DAILY_TURNOVER_EXCEEDED: Today's turnover ${today_turnover:.2f} + ${est_val:.2f} exceeds daily limit ${cfg.max_daily_turnover_usd}"
        )

    # 8. Fractional Shares Precision & Minimums Guard
    is_fractional = round(qty % 1, 6) != 0
    if is_fractional:
        if qty < 0.0001:
            passed = False
            reasons.append(f"FRACTIONAL_MIN_QTY: Quantity {qty} is below Webull minimum threshold of 0.0001 shares")
        if est_val < 1.00:
            passed = False
            reasons.append(f"FRACTIONAL_MIN_VALUE: Fractional orders require minimum value of $1.00 USD (current: ${est_val:.2f})")

    # 9. Fractional Shares vs Limit Order Collar Guard
    if is_fractional and ord_type == "LIMIT":
        price_dev_pct = round(abs(target_px - curr_px) / curr_px * 100, 2) if curr_px > 0 else 0.0
        if price_dev_pct > 10.0:
            passed = False
            reasons.append(
                f"FRACTIONAL_LIMIT_COLLAR_EXCEEDED: Fractional limit price ${target_px} deviates {price_dev_pct}% "
                f"from market price ${curr_px} (max allowable collar is ±10%). "
                "Fractional limit orders with wide collars are rejected by Webull dealer inventory."
            )

    # 10. Fractional Session Notice
    session_info = get_market_session_info()
    session_notice = None
    if is_fractional and session_info.get("session") != "REGULAR":
        session_notice = "Note: Fractional shares only trade during CORE regular market hours (09:30-16:00 ET). Order will be queued for the next market open."

    # 11. Real Webull Broker Preview (Dry-Run in LIVE Mode)
    broker_preview_passed = None
    if cfg.mode == "live":
        try:
            service = WebullService()
            wb_prev = service.preview_order([{
                "symbol": sym,
                "side": side,
                "order_type": ord_type,
                "price": target_px,
                "qty": qty
            }])
            broker_preview_passed = wb_prev.get("passed", False)
            if not broker_preview_passed:
                passed = False
                err_msg = wb_prev.get("error", "Broker rejected preview")
                reasons.append(f"WEBULL_BROKER_PREVIEW_REJECT: {err_msg}")
        except Exception as exc:
            passed = False
            broker_preview_passed = False
            reasons.append(f"WEBULL_SERVICE_UNAVAILABLE: {exc}")

    return {
        "status": "success",
        "passed": passed,
        "reasons": reasons,
        "violations": reasons,
        "symbol": sym,
        "side": side,
        "qty": qty,
        "is_fractional": is_fractional,
        "fractional_session_notice": session_notice,
        "broker_preview_verified": broker_preview_passed,
        "order_type": ord_type,
        "current_price": curr_px,
        "estimated_cost_usd": est_val,
        "estimated_value_usd": est_val,
        "estimated_fee_usd": est_fee,
        "today_turnover_usd": round(today_turnover, 2),
        "current_cash_usd": round(cash, 2),
        "current_nav_usd": round(current_nav, 2),
        "post_trade_nav_pct": post_pct if side == "BUY" else 0.0,
        "mode": cfg.mode,
        **({"portfolio": "playground"} if pf == "playground" else {})
    }


@router.post("/orders/preview")
def preview_muse_order(
    payload: OrderPreviewRequest,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/orders/preview
    Dry-run ตรวจสอบความเสี่ยงทั้งหมด หากผ่าน (passed: true) จะออก single-use capability token (preview_id)
    ที่มีอายุ PREVIEW_TTL_SEC (ค่าเริ่มต้น 120 วินาที) สำหรับนำไปใช้ใน POST /api/muse/orders
    (preview_id ผูกกับ portfolio ด้วย — ใช้ข้าม portfolio ไม่ได้)
    """
    _sp_ctx = (
        get_sqlite_static_pool_lock()
        if ("get_sqlite_static_pool_lock" in globals() and "is_static_pool_bind" in globals() and is_static_pool_bind(engine))
        else None
    )
    if _sp_ctx is not None:
        _sp_ctx.acquire()
    try:
        cfg = get_muse_config(db, portfolio=portfolio)
        if auth_role != Role.HUMAN and cfg.mode != "paper":
            raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
        client_id = payload.client_order_id.strip()
        if not client_id:
            _reject_order_400(["CLIENT_ORDER_ID_REQUIRED: client_order_id cannot be empty"])

        sym = payload.symbol.strip().upper()
        side = payload.side.strip().upper()
        ord_type = payload.resolved_order_type()
        lim_px = payload.resolved_limit_price()
        qty = float(payload.qty)

        approved_agent_decision = resolve_live_agent_decision(
            db, payload.agent_decision_id, portfolio=portfolio, mode=cfg.mode, symbol=sym, side=side,
        )
        res = _evaluate_order_risk(db, cfg, sym, side, qty, ord_type, lim_px, portfolio=portfolio)
        res["client_order_id"] = client_id
        if approved_agent_decision is not None:
            res["agent_decision"] = approved_agent_decision

        if res["passed"]:
            ttl_sec = int(os.getenv("PREVIEW_TTL_SEC", "120"))
            now_utc = datetime.now(timezone.utc)
            exp_utc = now_utc + timedelta(seconds=ttl_sec)
            prev_id = uuid.uuid4().hex
            p_hash = _compute_preview_hash(
                cfg.mode, client_id, sym, side, qty, ord_type, lim_px, portfolio=portfolio,
                approved_agent_decision=approved_agent_decision,
            )

            prev_rec = MuseOrderPreview(
                preview_id=prev_id,
                portfolio=portfolio,
                mode=cfg.mode,
                client_order_id=client_id,
                symbol=sym,
                side=side,
                quantity=round(qty, 6),
                order_type=ord_type,
                limit_price=round(float(lim_px), 4) if (ord_type == "LIMIT" and lim_px is not None) else None,
                params_hash=p_hash,
                status="ISSUED",
                created_at=now_utc,
                expires_at=exp_utc
            )
            db.add(prev_rec)
            db.commit()

            res["preview_id"] = prev_id
            res["preview_expires_at"] = exp_utc.isoformat()
        else:
            res["preview_id"] = None
            res["preview_expires_at"] = None

        return res
    finally:
        if _sp_ctx is not None:
            _sp_ctx.release()


class SubmitOrderRequest(BaseModel):
    client_order_id: str = Field(..., description="Mandatory Idempotency Key (unique)")
    preview_id: Optional[str] = Field(None, description="Mandatory Single-Use Capability Token from POST /api/muse/orders/preview")
    symbol: str
    side: str = Field(..., description="BUY or SELL")
    qty: float = Field(..., gt=0)
    order_type: Optional[str] = Field(None, description="LIMIT or MARKET")
    type: Optional[str] = Field(None, description="Alias for order_type")
    limit_price: Optional[float] = None
    price: Optional[float] = Field(None, description="Alias for limit_price")
    reason: str = Field(..., min_length=3, description="Mandatory trading thesis/reason for audit log")
    signal_snapshot: Optional[dict] = Field(None, description="Snapshot of momentum/signals used")
    provider: Optional[str] = Field(None, description="Optional agent provider metadata (e.g. 'xai', 'openai')")
    model: Optional[str] = Field(None, description="Optional agent model/version metadata (e.g. 'grok-3')")
    agent_decision_id: Optional[str] = Field(None, max_length=128, description="Same Muse proposal as in the approved live preview")

    def resolved_order_type(self) -> str:
        return (self.order_type or self.type or "LIMIT").strip().upper()

    def resolved_limit_price(self) -> Optional[float]:
        return self.limit_price if self.limit_price is not None else self.price

def _apply_subledger_trade(db: Session, cfg: MuseConfig, mode: str, sym: str, side: str, qty: float, fill_px: float, fee_usd: float, portfolio: str = "main"):
    """อัปเดตยอดเงินสดและจำนวนหุ้นใน Sub-Ledger ทั้งโหมด paper และ live ให้ตรงกัน 100% (แยกตาม portfolio)"""
    if not isinstance(fee_usd, (int, float)) or not math.isfinite(fee_usd) or fee_usd < 0:
        raise HTTPException(
            status_code=400,
            detail=f"INVALID_FEE: fee_usd must be a finite non-negative number, got {fee_usd}"
        )
    if not isinstance(qty, (int, float)) or not math.isfinite(qty) or qty <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"INVALID_QUANTITY: qty must be a positive finite number, got {qty}"
        )
    if not isinstance(fill_px, (int, float)) or not math.isfinite(fill_px) or fill_px <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"INVALID_PRICE: fill_px must be a positive finite number, got {fill_px}"
        )

    pf = (portfolio or "main").strip().lower()
    order_val = round(qty * fill_px, 2)
    pos = db.query(MusePosition).filter(
        MusePosition.portfolio == pf,
        MusePosition.mode == mode,
        MusePosition.symbol == sym
    ).first()

    if side == "BUY":
        total_cost = round(order_val + fee_usd, 2)
        if mode == "live":
            updated_rows = db.query(MuseConfig).filter(
                MuseConfig.portfolio == pf,
                MuseConfig.live_allocated_cash_usd >= total_cost
            ).update(
                {MuseConfig.live_allocated_cash_usd: MuseConfig.live_allocated_cash_usd - total_cost},
                synchronize_session=False
            )
        else:
            updated_rows = db.query(MuseConfig).filter(
                MuseConfig.portfolio == pf,
                MuseConfig.paper_cash_usd >= total_cost
            ).update(
                {MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd - total_cost},
                synchronize_session=False
            )

        if updated_rows != 1:
            db.rollback()
            fresh_cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
            current_cash = float(fresh_cfg.live_allocated_cash_usd if (fresh_cfg and mode == "live") else (fresh_cfg.paper_cash_usd if fresh_cfg else 0.0))
            raise HTTPException(
                status_code=400,
                detail=f"INSUFFICIENT_CASH: available cash ${current_cash:.2f} is less than required ${total_cost:.2f} (${order_val:.2f} + ${fee_usd:.2f} fee)"
            )

        db.refresh(cfg)

        if pos:
            old_qty = float(pos.quantity)
            old_cost = float(pos.avg_cost)
            new_qty = round(old_qty + qty, 6)
            new_cost = round(((old_qty * old_cost) + order_val + fee_usd) / new_qty, 4) if new_qty > 0 else fill_px
            pos.quantity = new_qty
            pos.avg_cost = new_cost
            pos.last_price = fill_px
            pos.market_value = round(new_qty * fill_px, 2)
            pos.unrealized_pnl = round((new_qty * fill_px) - (new_qty * new_cost), 2)
        else:
            pos = MusePosition(
                portfolio=pf,
                mode=mode,
                symbol=sym,
                quantity=round(qty, 6),
                avg_cost=round((order_val + fee_usd) / qty, 4) if qty > 0 else fill_px,
                last_price=fill_px,
                market_value=order_val,
                unrealized_pnl=round(-fee_usd, 2),
                currency="USD"
            )
            db.add(pos)
    elif side == "SELL":
        if not pos or float(pos.quantity) < qty:
            held = float(pos.quantity) if pos else 0.0
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail=f"INSUFFICIENT_POSITION: cannot sell {qty} shares, only {held} held"
            )

        gross_proceeds = round(qty * fill_px, 2)
        net_proceeds = round(gross_proceeds - fee_usd, 2)

        if net_proceeds < 0:
            fee_shortfall = round(-net_proceeds, 2)
            if mode == "live":
                updated_rows = db.query(MuseConfig).filter(
                    MuseConfig.portfolio == pf,
                    MuseConfig.live_allocated_cash_usd >= fee_shortfall
                ).update(
                    {MuseConfig.live_allocated_cash_usd: MuseConfig.live_allocated_cash_usd + net_proceeds},
                    synchronize_session=False
                )
            else:
                updated_rows = db.query(MuseConfig).filter(
                    MuseConfig.portfolio == pf,
                    MuseConfig.paper_cash_usd >= fee_shortfall
                ).update(
                    {MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd + net_proceeds},
                    synchronize_session=False
                )
            if updated_rows != 1:
                db.rollback()
                fresh_cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
                current_cash = float(fresh_cfg.live_allocated_cash_usd if (fresh_cfg and mode == "live") else (fresh_cfg.paper_cash_usd if fresh_cfg else 0.0))
                raise HTTPException(
                    status_code=400,
                    detail=f"INSUFFICIENT_CASH_FOR_FEE: fee exceeds gross proceeds by ${fee_shortfall:.2f} and available cash ${current_cash:.2f} is insufficient"
                )
        else:
            if mode == "live":
                db.query(MuseConfig).filter(MuseConfig.portfolio == pf).update(
                    {MuseConfig.live_allocated_cash_usd: MuseConfig.live_allocated_cash_usd + net_proceeds},
                    synchronize_session=False
                )
            else:
                db.query(MuseConfig).filter(MuseConfig.portfolio == pf).update(
                    {MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd + net_proceeds},
                    synchronize_session=False
                )

        db.refresh(cfg)

        old_qty = float(pos.quantity)
        rem_qty = old_qty - qty
        if rem_qty <= 1e-6:
            rem_qty = 0.0
        else:
            rem_qty = round(rem_qty, 6)
        pos.quantity = rem_qty
        if rem_qty == 0.0:
            pos.avg_cost = 0.0
        pos.market_value = round(rem_qty * fill_px, 2)
        pos.unrealized_pnl = round((rem_qty * fill_px) - (rem_qty * float(pos.avg_cost)), 2) if rem_qty > 0 else 0.0

_portfolio_execution_locks = collections.defaultdict(threading.Lock)
_portfolio_execution_locks_guard = threading.Lock()

def _get_portfolio_lock(portfolio: str):
    if is_static_pool_bind(engine):
        return get_sqlite_static_pool_lock()
    with _portfolio_execution_locks_guard:
        return _portfolio_execution_locks[portfolio]

@router.post("/orders")
def submit_muse_order(
    payload: SubmitOrderRequest,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/orders
    ส่งคำสั่งซื้อขายจริงหรือจำลองของ Muse
    * บังคับ client_order_id (Idempotency Key): หากส่งซ้ำจะคืนออร์เดอร์เดิม ไม่ยิงซ้ำเด็ดขาด
    * บังคับฟิลด์ reason สำหรับ Audit Log
    * ตรวจสอบ Risk Limits ฝั่ง Server ทุกครั้ง
    * Idempotency แยกตาม (portfolio, client_order_id)
    """
    _sp_ctx = (
        get_sqlite_static_pool_lock()
        if ("get_sqlite_static_pool_lock" in globals() and "is_static_pool_bind" in globals() and is_static_pool_bind(engine))
        else None
    )
    if _sp_ctx is not None:
        with _sp_ctx:
            pre_cfg = get_muse_config(db, portfolio=portfolio)
    else:
        pre_cfg = get_muse_config(db, portfolio=portfolio)
    if auth_role != Role.HUMAN and pre_cfg.mode != "paper":
        raise HTTPException(status_code=403, detail="Live trading requires Human authorization")

    _req = db.info.get("request") if isinstance(getattr(db, "info", None), dict) else None
    _principal = getattr(getattr(_req, "state", None), "auth_principal", None) if _req is not None else None
    _is_beta = bool(_principal and _principal.is_beta)
    x_agent_provider = _req.headers.get("x-agent-provider") if _req is not None else None
    x_agent_model = _req.headers.get("x-agent-model") if _req is not None else None

    portfolio_lock = _get_portfolio_lock(portfolio)
    with portfolio_lock:
        # Lock MuseConfig row to serialize shared portfolio cash across concurrent requests
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).with_for_update().first()
        if not cfg:
            cfg = get_muse_config(db, portfolio=portfolio)
            cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).with_for_update().first()
        else:
            db.refresh(cfg)
        if auth_role != Role.HUMAN and cfg.mode != "paper":
            raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
        if portfolio == "playground" and cfg.mode != "paper":
            cfg.mode = "paper"
        client_id = payload.client_order_id.strip()
        sym = payload.symbol.strip().upper()
        side = payload.side.strip().upper()
        ord_type = payload.resolved_order_type()
        lim_px = payload.resolved_limit_price()
        qty = float(payload.qty)

        # 1. Idempotency Check: คืน Order เดิมทันทีถ้ามี client_order_id นี้อยู่แล้ว
        # พร้อม Auto-Reconcile กับ Webull V3 ทันทีหากเป็น Live Order ที่ยังค้างอยู่ เพื่อให้ Muse รู้สถานะจริงทันทีโดยไม่ต้องยิง GET ซ้ำ!
        existing_order = db.query(MuseOrder).filter(
            MuseOrder.portfolio == portfolio,
            MuseOrder.client_order_id == client_id
        ).first()
        if existing_order:
            if auth_role != Role.HUMAN and existing_order.mode != "paper":
                raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
            if existing_order.mode == "live" and existing_order.status in ("SUBMITTED", "PENDING", "PARTIAL", "PARTIAL_FILLED"):
                try:
                    reconcile_single_order(db, existing_order)
                except Exception as e:
                    print(f"! Warning: Idempotent live reconciliation failed for {existing_order.client_order_id}: {e}")

            idem_resp = {
                "status": "IDEMPOTENT_HIT",
                "order_status": existing_order.status,
                "mode": existing_order.mode,
                "client_order_id": existing_order.client_order_id,
                "broker_order_id": existing_order.broker_order_id,
                "symbol": existing_order.symbol,
                "side": existing_order.side,
                "qty": float(existing_order.quantity),
                "filled_qty": float(existing_order.filled_qty),
                "avg_fill_price": float(existing_order.avg_fill_price) if existing_order.avg_fill_price else None,
                "message": "Order already processed with this client_order_id. Returning live-reconciled existing order.",
                "order": {
                    "client_order_id": existing_order.client_order_id,
                    "broker_order_id": existing_order.broker_order_id,
                    "status": existing_order.status,
                    "order_status": existing_order.status,
                    "mode": existing_order.mode,
                    "symbol": existing_order.symbol,
                    "side": existing_order.side,
                    "qty": float(existing_order.quantity),
                    "filled_qty": float(existing_order.filled_qty),
                    "avg_fill_price": float(existing_order.avg_fill_price) if existing_order.avg_fill_price else None,
                    "reason": existing_order.reason,
                    "created_at": existing_order.created_at.isoformat() if existing_order.created_at else None,
                    "updated_at": existing_order.updated_at.isoformat() if existing_order.updated_at else None
                }
            }
            if portfolio == "playground":
                idem_resp["portfolio"] = "playground"
            return idem_resp

        # 2. Single-Use Capability Token (preview_id) Validation (ตามลำดับ A1 เป๊ะ)
        prev_id = (payload.preview_id or "").strip()
        if not prev_id:
            _reject_order_400(
                ["PREVIEW_REQUIRED: preview_id is required to place an order. Call POST /api/muse/orders/preview first."],
                message="Order rejected: preview_id is required"
            )

        # ล็อกแถว preview_id ด้วย with_for_update() เพื่อป้องกัน Race Condition กรณีส่งคู่ขนาน
        prev_rec = db.query(MuseOrderPreview).filter(
            MuseOrderPreview.preview_id == prev_id
        ).with_for_update().first()

        if not prev_rec:
            if _is_beta:
                raise HTTPException(
                    status_code=403,
                    detail="Forbidden: Preview capability token unavailable for this portfolio",
                )
            _reject_order_400(
                [f"PREVIEW_INVALID: preview_id '{prev_id}' does not exist"],
                message="Order rejected: invalid preview_id"
            )

        prev_pf = (getattr(prev_rec, "portfolio", None) or "main").strip().lower()
        if _is_beta and prev_pf != portfolio:
            db.rollback()
            raise HTTPException(
                status_code=403,
                detail="Forbidden: Preview capability token unavailable for this portfolio",
            )

        if prev_rec.status == "CONSUMED":
            # Check if an order already exists for this client_order_id (parallel identical request race)
            existing_order = db.query(MuseOrder).filter(
                MuseOrder.portfolio == portfolio,
                MuseOrder.client_order_id == client_id
            ).first()
            if existing_order:
                idem_resp = {
                    "status": "IDEMPOTENT_HIT",
                    "order_status": existing_order.status,
                    "mode": existing_order.mode,
                    "client_order_id": existing_order.client_order_id,
                    "broker_order_id": existing_order.broker_order_id,
                    "symbol": existing_order.symbol,
                    "side": existing_order.side,
                    "qty": float(existing_order.quantity),
                    "filled_qty": float(existing_order.filled_qty),
                    "avg_fill_price": float(existing_order.avg_fill_price) if existing_order.avg_fill_price else None,
                    "message": "Order already processed with this client_order_id. Returning live-reconciled existing order.",
                    "order": {
                        "client_order_id": existing_order.client_order_id,
                        "broker_order_id": existing_order.broker_order_id,
                        "status": existing_order.status,
                        "order_status": existing_order.status,
                        "mode": existing_order.mode,
                        "symbol": existing_order.symbol,
                        "side": existing_order.side,
                        "qty": float(existing_order.quantity),
                        "filled_qty": float(existing_order.filled_qty),
                        "avg_fill_price": float(existing_order.avg_fill_price) if existing_order.avg_fill_price else None,
                        "reason": existing_order.reason,
                        "created_at": existing_order.created_at.isoformat() if existing_order.created_at else None,
                        "updated_at": existing_order.updated_at.isoformat() if existing_order.updated_at else None
                    }
                }
                if portfolio == "playground":
                    idem_resp["portfolio"] = "playground"
                return idem_resp

            _reject_order_400(
                [f"PREVIEW_CONSUMED: preview_id '{prev_id}' has already been used"],
                message="Order rejected: preview_id already consumed"
            )

        now_utc = datetime.now(timezone.utc)
        exp_dt = prev_rec.expires_at if prev_rec.expires_at.tzinfo else prev_rec.expires_at.replace(tzinfo=timezone.utc)
        if now_utc > exp_dt:
            _reject_order_400(
                [f"PREVIEW_EXPIRED: preview_id '{prev_id}' expired at {exp_dt.isoformat()}"],
                message="Order rejected: preview_id expired"
            )

        # 3. ตรวจสอบความตรงกันของพารามิเตอร์ทั้งหมด + Hash (PREVIEW_MISMATCH)
        mismatches = []
        if prev_pf != portfolio:
            mismatches.append(f"PREVIEW_MISMATCH: portfolio differs from preview ({prev_pf} != {portfolio})")
        if prev_rec.mode != cfg.mode:
            mismatches.append(f"PREVIEW_MISMATCH: mode differs from preview ({prev_rec.mode} != {cfg.mode})")
        if prev_rec.client_order_id != client_id:
            mismatches.append(f"PREVIEW_MISMATCH: client_order_id differs from preview ({prev_rec.client_order_id} != {client_id})")
        if prev_rec.symbol != sym:
            mismatches.append(f"PREVIEW_MISMATCH: symbol differs from preview ({prev_rec.symbol} != {sym})")
        if prev_rec.side != side:
            mismatches.append(f"PREVIEW_MISMATCH: side differs from preview ({prev_rec.side} != {side})")
        if abs(float(prev_rec.quantity) - qty) > 1e-6:
            mismatches.append(f"PREVIEW_MISMATCH: qty differs from preview ({float(prev_rec.quantity)} != {qty})")
        if prev_rec.order_type != ord_type:
            mismatches.append(f"PREVIEW_MISMATCH: order_type differs from preview ({prev_rec.order_type} != {ord_type})")

        prev_lp = float(prev_rec.limit_price) if prev_rec.limit_price is not None else None
        curr_lp = float(lim_px) if (ord_type == "LIMIT" and lim_px is not None) else None
        if (prev_lp is None) != (curr_lp is None) or (prev_lp is not None and curr_lp is not None and abs(prev_lp - curr_lp) > 1e-4):
            mismatches.append(f"PREVIEW_MISMATCH: limit_price differs from preview ({prev_lp} != {curr_lp})")

        approved_agent_decision = resolve_live_agent_decision(
            db, payload.agent_decision_id, portfolio=portfolio, mode=cfg.mode, symbol=sym, side=side,
        )
        expected_hash = _compute_preview_hash(
            cfg.mode, client_id, sym, side, qty, ord_type, lim_px, portfolio=portfolio,
            approved_agent_decision=approved_agent_decision,
        )
        if not mismatches and prev_rec.params_hash != expected_hash:
            mismatches.append("PREVIEW_MISMATCH: request parameter hash does not match preview record")

        if mismatches:
            db.rollback()
            _reject_order_400(mismatches, message="Order rejected: parameters do not match preview")

        # 4. รัน Risk Engine ซ้ำเต็มรูปแบบ (เผื่อเพดาน/เงินสด/Kill Switch เปลี่ยนหลังออก preview)
        preview_res = _evaluate_order_risk(db, cfg, sym, side, qty, ord_type, lim_px, portfolio=portfolio)
        if not preview_res["passed"]:
            db.rollback()
            _reject_order_400(preview_res["reasons"], message="Order rejected by server risk limits")

        # 5. Mark preview เป็น CONSUMED แบบ Atomic ใน Transaction เดียวกับการสร้าง Order
        consumed_rows = db.query(MuseOrderPreview).filter(
            MuseOrderPreview.preview_id == prev_id,
            MuseOrderPreview.status == "ISSUED"
        ).update(
            {"status": "CONSUMED", "consumed_at": now_utc},
            synchronize_session=False
        )
        if consumed_rows != 1:
            db.rollback()
            _reject_order_400(
                [f"PREVIEW_CONSUMED: preview_id '{prev_id}' has already been used"],
                message="Order rejected: preview_id already consumed"
            )

        curr_px = preview_res["current_price"]
        fill_px = float(lim_px) if (ord_type == "LIMIT" and lim_px and lim_px > 0) else curr_px
        est_fee = preview_res["estimated_fee_usd"]

        # Sanitize user signal_snapshot: strip any reserved execution/attribution keys so client cannot inject spoofed traces or identities
        user_signal_dict = None
        if payload.signal_snapshot:
            if isinstance(payload.signal_snapshot, dict):
                user_signal_dict = dict(payload.signal_snapshot)
            elif isinstance(payload.signal_snapshot, str):
                try:
                    parsed_s = json.loads(payload.signal_snapshot)
                    if isinstance(parsed_s, dict):
                        user_signal_dict = parsed_s
                except Exception:
                    user_signal_dict = {"raw": payload.signal_snapshot}
            else:
                user_signal_dict = {}

            if user_signal_dict:
                for reserved_k in (
                    "tranches",
                    "cumulative_fee",
                    "executions",
                    "system_executions",
                    "execution_records",
                    "execution_trace",
                    "agent_attribution",
                    "approved_agent_decision",
                    "agent_id",
                    "_attribution_proof",
                    "attribution_proof",
                    "_proof",
                ):
                    user_signal_dict.pop(reserved_k, None)

        initiated_by = "muse" if auth_role == Role.MUSE else "user"
        server_attribution = build_server_attribution(
            auth_role,
            provider=payload.provider or x_agent_provider or (_principal.provider if _principal else None),
            model=payload.model or x_agent_model or (_principal.model if _principal else None),
        )
        if user_signal_dict is None:
            user_signal_dict = {}
        user_signal_dict["agent_attribution"] = sign_order_attribution(
            server_attribution,
            portfolio=portfolio,
            client_order_id=client_id,
            mode=cfg.mode,
            symbol=sym,
            side=side,
            initiated_by=initiated_by,
            approved_agent_decision=approved_agent_decision,
        )

        signal_json = json.dumps(user_signal_dict) if user_signal_dict else None

        # 3. Execution: โหมด PAPER
        if cfg.mode == "paper":
            try:
                fill_res = simulate_paper_fill(
                    order_type=ord_type,
                    side=side,
                    quantity=qty,
                    market_price=curr_px,
                    limit_price=lim_px,
                    fee_per_share=0.005,
                    min_fee=0.20,
                )
            except Validation as e:
                db.rollback()
                _reject_order_400([str(e)], message="Paper order rejected: validation failed")

            if fill_res.status == "REJECTED":
                db.rollback()
                _reject_order_400([fill_res.reason or "Paper order rejected by fill engine"], message="Paper order rejected")

            broker_id = f"{'pg_' if portfolio == 'playground' else ''}paper_{int(time.time() * 1000)}"

            if fill_res.status == "PENDING":
                new_order = MuseOrder(
                    portfolio=portfolio,
                    client_order_id=client_id,
                    broker_order_id=broker_id,
                    mode="paper",
                    symbol=sym,
                    side=side,
                    order_type=ord_type,
                    limit_price=lim_px,
                    quantity=qty,
                    filled_qty=0.0,
                    avg_fill_price=None,
                    status="PENDING",
                    reason=payload.reason,
                    signal_snapshot=signal_json,
                    execution_records=None,
                    initiated_by="muse" if auth_role == Role.MUSE else "user"
                )
                db.add(new_order)
                db.commit()

                paper_resp = {
                    "status": "SUCCESS",
                    "mode": "paper",
                    "order_status": "PENDING",
                    "message": f"[PAPER{'/PLAYGROUND' if portfolio == 'playground' else ''}] Order {side} {qty} {sym} is PENDING: {fill_res.reason}",
                    "order": {
                        "client_order_id": client_id,
                        "broker_order_id": broker_id,
                        "symbol": sym,
                        "side": side,
                        "qty": qty,
                        "filled_qty": 0.0,
                        "avg_fill_price": None,
                        "status": "PENDING",
                        "order_status": "PENDING",
                        "reason": payload.reason
                    }
                }
                if portfolio == "playground":
                    paper_resp["portfolio"] = "playground"
                    paper_resp["order"]["portfolio"] = "playground"
                return paper_resp

            # FILLED or PARTIAL
            actual_fill_px = fill_res.avg_fill_price
            actual_filled_qty = fill_res.filled_qty
            actual_fee = fill_res.estimated_fee
            order_status = "FILLED" if fill_res.status == "FILLED" else "PARTIAL"

            _apply_subledger_trade(db, cfg, "paper", sym, side, actual_filled_qty, actual_fill_px, actual_fee, portfolio=portfolio)

            now_utc = datetime.now(timezone.utc)
            now_iso = now_utc.isoformat()
            now_ns = time.time_ns()
            seq = next(_global_exec_seq)
            exec_rec = [{
                "qty": actual_filled_qty,
                "price": actual_fill_px,
                "fee": actual_fee,
                "executed_at": now_iso,
                "exec_time_ns": now_ns,
                "seq": seq,
            }]
            exec_json = json.dumps(exec_rec)

            new_order = MuseOrder(
                portfolio=portfolio,
                client_order_id=client_id,
                broker_order_id=broker_id,
                mode="paper",
                symbol=sym,
                side=side,
                order_type=ord_type,
                limit_price=lim_px,
                quantity=qty,
                filled_qty=actual_filled_qty,
                avg_fill_price=actual_fill_px,
                status=order_status,
                reason=payload.reason,
                signal_snapshot=signal_json,
                execution_records=exec_json,
                initiated_by="muse" if auth_role == Role.MUSE else "user"
            )
            db.add(new_order)
            try:
                db.commit()
            except Exception:
                db.rollback()
                dup = db.query(MuseOrder).filter(
                    MuseOrder.portfolio == portfolio,
                    MuseOrder.client_order_id == client_id
                ).first()
                if dup:
                    return {
                        "status": "IDEMPOTENT_HIT",
                        "order_status": dup.status,
                        "mode": dup.mode,
                        "client_order_id": dup.client_order_id,
                        "broker_order_id": dup.broker_order_id,
                        "symbol": dup.symbol,
                        "side": dup.side,
                        "qty": float(dup.quantity),
                        "filled_qty": float(dup.filled_qty),
                        "avg_fill_price": float(dup.avg_fill_price) if dup.avg_fill_price else None,
                        "order": {
                            "client_order_id": dup.client_order_id,
                            "broker_order_id": dup.broker_order_id,
                            "status": dup.status,
                            "order_status": dup.status,
                            "symbol": dup.symbol,
                            "side": dup.side,
                            "qty": float(dup.quantity),
                            "filled_qty": float(dup.filled_qty),
                            "avg_fill_price": float(dup.avg_fill_price) if dup.avg_fill_price else None,
                            "reason": dup.reason
                        }
                    }
                raise

            # Auto-classify theme in background
            try:
                classify_stock_theme([sym], db_session=db)
            except Exception:
                pass

            paper_resp = {
                "status": "SUCCESS",
                "mode": "paper",
                "order_status": order_status,
                "message": f"[PAPER{'/PLAYGROUND' if portfolio == 'playground' else ''}] Order {side} {qty} {sym} executed @ ${actual_fill_px} (fee ${actual_fee})",
                "order": {
                    "client_order_id": client_id,
                    "broker_order_id": broker_id,
                    "symbol": sym,
                    "side": side,
                    "qty": qty,
                    "filled_qty": actual_filled_qty,
                    "avg_fill_price": actual_fill_px,
                    "status": order_status,
                    "order_status": order_status,
                    "reason": payload.reason
                }
            }
            if portfolio == "playground":
                paper_resp["portfolio"] = "playground"
                paper_resp["order"]["portfolio"] = "playground"
            return paper_resp

        # 4. Execution: โหมด LIVE (ส่งคำสั่งจริงไป Webull OpenAPI V3 พร้อมตัดงบ Sub-Ledger ทันที)
        elif cfg.mode == "live":
            service = WebullService()
            live_payload = [{
                "client_order_id": client_id,
                "symbol": sym,
                "side": side,
                "order_type": ord_type,
                "price": fill_px,
                "qty": qty
            }]
            results = service.place_batch_orders(live_payload)
            res_0 = results[0] if results else {}

            if res_0.get("status") == "SUCCESS":
                detail = res_0.get("detail", {})
                broker_id = detail.get("order_id") if isinstance(detail, dict) else None
                if not broker_id:
                    broker_id = f"webull_{int(time.time()*1000)}"

                # ตัดเงินสดและอัปเดต Position ใน Live Sub-Ledger ทันทีเพื่อป้องกันการสั่งซื้อเกินงบที่ล็อกไว้
                _apply_subledger_trade(db, cfg, "live", sym, side, qty, fill_px, est_fee)

                new_order = MuseOrder(
                    portfolio=portfolio,
                    client_order_id=client_id,
                    broker_order_id=str(broker_id),
                    mode="live",
                    symbol=sym,
                    side=side,
                    order_type=ord_type,
                    limit_price=lim_px,
                    quantity=qty,
                    filled_qty=0.0,
                    avg_fill_price=fill_px,
                    status="SUBMITTED",
                    reason=payload.reason,
                    signal_snapshot=signal_json,
                    initiated_by=initiated_by
                )
                db.add(new_order)
                db.commit()

                # ลอง Reconcile ทันที 1 รอบเผื่อเป็น Market Order หรือ Limit ที่จับคู่ทันที
                try:
                    reconcile_single_order(db, new_order, service=service)
                except Exception:
                    pass

                try:
                    classify_stock_theme([sym], db_session=db)
                except Exception:
                    pass

                return {
                    "status": "SUCCESS",
                    "mode": "live",
                    "message": f"[LIVE] Real order {side} {qty} {sym} submitted to Webull",
                    "order": {
                        "client_order_id": new_order.client_order_id,
                        "broker_order_id": new_order.broker_order_id,
                        "symbol": new_order.symbol,
                        "side": new_order.side,
                        "qty": float(new_order.quantity),
                        "filled_qty": float(new_order.filled_qty),
                        "avg_fill_price": float(new_order.avg_fill_price) if new_order.avg_fill_price else None,
                        "status": new_order.status,
                        "reason": new_order.reason
                    }
                }
            else:
                fail_msg = res_0.get("detail", "Webull live order failed")
                new_order = MuseOrder(
                    portfolio=portfolio,
                    client_order_id=client_id,
                    broker_order_id=None,
                    mode="live",
                    symbol=sym,
                    side=side,
                    order_type=ord_type,
                    limit_price=lim_px,
                    quantity=qty,
                    filled_qty=0.0,
                    status="REJECTED",
                    reason=f"REJECTED: {fail_msg} | Original Reason: {payload.reason}",
                    signal_snapshot=signal_json,
                    initiated_by=initiated_by
                )
                db.add(new_order)
                db.commit()
                raise HTTPException(status_code=502, detail=f"Broker rejected order: {fail_msg}")

@router.post("/orders/reconcile")
def reconcile_orders_endpoint(
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/orders/reconcile
    สั่ง Reconcile สถานะคำสั่งซื้อขายจริง (Live Orders) ที่ยังค้างอยู่ทั้งหมดกับ Webull OpenAPI V3
    พร้อมคำนวณและปรับยอดเงินสดคงเหลือ / จำนวนหุ้นใน Sub-Ledger ให้ตรงกับพอร์ตจริง 100%
    """
    results = reconcile_all_pending_live_orders(db)
    return {
        "status": "success",
        "count": len(results),
        "reconciled_orders": results
    }

@router.get("/orders/{client_order_id}")
def get_muse_order_by_client_id(
    client_order_id: str,
    request: Request = None,
    portfolio: str = Depends(_authorize_pf_read_muse_auth),
    auth_role: Role = Depends(verify_owner_read_or_muse_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/orders/{client_order_id}
    ตรวจสอบสถานะ Order เฉพาะตัว พร้อม Auto-Reconcile กับ Webull OpenAPI V3 ทันที
    หากเป็น Live Order ที่ยังค้างสถานะ PENDING / SUBMITTED / PARTIAL
    """
    principal = _resolve_principal(auth_role, db, request=request)
    is_owner_read = principal.principal_type == "owner_google_read"
    order = db.query(MuseOrder).filter(
        MuseOrder.portfolio == portfolio,
        MuseOrder.client_order_id == client_order_id.strip()
    ).first()
    if not order:
        if principal.is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Order unavailable")
        raise HTTPException(status_code=404, detail="Order not found with specified client_order_id")

    # Auto-Reconcile live orders if not in terminal state (disabled for read-only owner sessions)
    if auth_role == Role.HUMAN and not is_owner_read and order.mode == "live" and order.status in ("SUBMITTED", "PENDING", "PARTIAL", "PARTIAL_FILLED"):
        try:
            reconcile_single_order(db, order)
        except Exception as e:
            print(f"! Warning: Live reconciliation failed for {order.client_order_id}: {e}")

    return {
        "status": "success",
        "client_order_id": order.client_order_id,
        "broker_order_id": order.broker_order_id,
        "mode": order.mode,
        "symbol": order.symbol,
        "side": order.side,
        "qty": float(order.quantity),
        "filled_qty": float(order.filled_qty),
        "avg_fill_price": float(order.avg_fill_price) if order.avg_fill_price else None,
        "order_status": order.status,
        "reason": order.reason,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
        **({"portfolio": "playground"} if portfolio == "playground" else {})
    }

@router.post("/orders/{client_order_id}/cancel")
def cancel_muse_order(
    client_order_id: str,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/orders/{client_order_id}/cancel
    ยกเลิกคำสั่งที่ยังไม่อยู่ในสถานะสำเร็จ พร้อมปรับปรุงยอดเงินสด/หุ้นคืน Sub-Ledger อัตโนมัติ
    """
    _sp_ctx = (
        get_sqlite_static_pool_lock()
        if ("get_sqlite_static_pool_lock" in globals() and "is_static_pool_bind" in globals() and is_static_pool_bind(engine))
        else None
    )
    if _sp_ctx is not None:
        _sp_ctx.acquire()
    try:
        order = db.query(MuseOrder).filter(
            MuseOrder.portfolio == portfolio,
            MuseOrder.client_order_id == client_order_id.strip()
        ).first()
        if not order:
            if _resolve_principal(auth_role, db).is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Order unavailable")
            raise HTTPException(status_code=404, detail="Order not found")
        if auth_role != Role.HUMAN and order.mode != "paper":
            raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
        if order.status in ("FILLED", "CANCELLED", "REJECTED"):
            raise HTTPException(status_code=400, detail=f"Cannot cancel order in state {order.status}")

        if order.mode == "paper":
            with _get_portfolio_lock(portfolio):
                locked_order = db.query(MuseOrder).filter(
                    MuseOrder.portfolio == portfolio,
                    MuseOrder.client_order_id == client_order_id.strip(),
                ).populate_existing().with_for_update().first()
                if not locked_order:
                    if _resolve_principal(auth_role, db).is_beta:
                        raise HTTPException(status_code=403, detail="Forbidden: Order unavailable")
                    raise HTTPException(status_code=404, detail="Order not found")
                if locked_order.mode != "paper":
                    raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
                if locked_order.status in ("FILLED", "CANCELLED", "REJECTED"):
                    raise HTTPException(status_code=400, detail=f"Cannot cancel order in state {locked_order.status}")
                updated = (
                    db.query(MuseOrder)
                    .filter(
                        MuseOrder.portfolio == portfolio,
                        MuseOrder.client_order_id == client_order_id.strip(),
                        MuseOrder.mode == "paper",
                        ~MuseOrder.status.in_(["FILLED", "CANCELLED", "REJECTED"]),
                    )
                    .update(
                        {
                            MuseOrder.status: "CANCELLED",
                            MuseOrder.updated_at: datetime.now(timezone.utc),
                        },
                        synchronize_session=False,
                    )
                )
                if updated != 1:
                    db.rollback()
                    raise HTTPException(status_code=409, detail="Order state changed concurrently; retry cancel check")
                db.commit()
                return {"status": "success", "message": f"[PAPER] Order {client_order_id} cancelled"}
        else:
            # In live mode, call Webull cancel and reconcile sub-ledger with assume_cancelled=True
            try:
                service = WebullService()
                service.cancel_order(client_order_id=order.client_order_id)
                reconcile_single_order(db, order, service=service, force=True, assume_cancelled=True)
                return {
                    "status": "success",
                    "message": f"[LIVE] Webull order {client_order_id} cancel requested & reconciled",
                    "order_status": order.status,
                    "filled_qty": float(order.filled_qty)
                }
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Cancel failed on Webull: {e}")
    finally:
        if _sp_ctx is not None:
            _sp_ctx.release()

class FillTrancheRequest(BaseModel):
    tranche_qty: float = Field(..., gt=0, description="Quantity filled in this tranche")
    tranche_price: float = Field(..., gt=0, description="Execution price for this tranche")
    fee_usd: Optional[float] = Field(None, ge=0, description="Optional custom fee for this tranche (must be non-negative)")

@router.post("/orders/{client_order_id}/fill-tranche")
def fill_paper_order_tranche(
    client_order_id: str,
    payload: FillTrancheRequest,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/orders/{client_order_id}/fill-tranche
    จำลองการจับคู่คำสั่งซื้อขายทีละ Tranche สำหรับ Paper Order
    อัปเดตสถานะ PENDING -> PARTIAL -> FILLED พร้อมคำนวณ VWAP และตัดงบ Sub-Ledger ตามจริง
    """
    # 1. Payload validation (finite numbers, non-negative fee)
    if not isinstance(payload.tranche_qty, (int, float)) or not math.isfinite(payload.tranche_qty) or payload.tranche_qty <= 0:
        raise HTTPException(status_code=400, detail="INVALID_QUANTITY: tranche_qty must be a positive finite number")
    if not isinstance(payload.tranche_price, (int, float)) or not math.isfinite(payload.tranche_price) or payload.tranche_price <= 0:
        raise HTTPException(status_code=400, detail="INVALID_PRICE: tranche_price must be a positive finite number")
    if payload.fee_usd is not None:
        if not isinstance(payload.fee_usd, (int, float)) or not math.isfinite(payload.fee_usd) or payload.fee_usd < 0:
            raise HTTPException(status_code=400, detail=f"INVALID_FEE: fee_usd must be a finite non-negative number, got {payload.fee_usd}")

    principal = _resolve_principal(auth_role, db)
    portfolio_lock = _get_portfolio_lock(portfolio)
    with portfolio_lock:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).with_for_update().first()
        if not cfg:
            if principal.is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Portfolio unavailable")
            cfg = get_muse_config(db, portfolio=portfolio)

        order = db.query(MuseOrder).filter(
            MuseOrder.portfolio == portfolio,
            MuseOrder.client_order_id == client_order_id.strip()
        ).with_for_update().first()
        if not order:
            if principal.is_beta:
                raise HTTPException(status_code=403, detail="Forbidden: Order unavailable")
            raise HTTPException(status_code=404, detail="Order not found")
        if auth_role != Role.HUMAN and order.mode != "paper":
            raise HTTPException(status_code=403, detail="Live trading requires Human authorization")
        if order.mode != "paper":
            raise HTTPException(status_code=400, detail="Tranche fills are only supported for paper orders")
        if order.status not in ("PENDING", "PARTIAL"):
            raise HTTPException(status_code=400, detail=f"Cannot fill tranche for order in state {order.status}")

        # 2. Kill switch check (close-only semantics: halt blocks BUY fills)
        if cfg.trading_halted and order.side.upper() == "BUY":
            raise HTTPException(
                status_code=400,
                detail="TRADING_HALTED: Kill switch is active. BUY orders cannot be filled while trading is halted.",
            )

        # 3. Limit price and price band checks
        ord_type = (order.order_type or "").upper()
        ord_side = (order.side or "").upper()
        if ord_type == "LIMIT" and order.limit_price is not None:
            lim_px = float(order.limit_price)
            if ord_side == "BUY" and payload.tranche_price > lim_px + 1e-6:
                raise HTTPException(
                    status_code=400,
                    detail=f"LIMIT_PRICE_EXCEEDED: Tranche price ${payload.tranche_price:.2f} exceeds BUY limit ${lim_px:.2f}",
                )
            if ord_side == "SELL" and payload.tranche_price < lim_px - 1e-6:
                raise HTTPException(
                    status_code=400,
                    detail=f"LIMIT_PRICE_EXCEEDED: Tranche price ${payload.tranche_price:.2f} is below SELL limit ${lim_px:.2f}",
                )
            if lim_px > 0:
                dev = abs(payload.tranche_price - lim_px) / lim_px
                if dev > 0.20 + 1e-6:
                    raise HTTPException(
                        status_code=400,
                        detail=f"PRICE_BAND_EXCEEDED: Tranche price ${payload.tranche_price:.2f} exceeds 20% price band from limit ${lim_px:.2f}",
                    )

        # Capture pre-existing filled quantity and avg price BEFORE processing new tranche
        prior_filled_qty = float(getattr(order, "filled_qty", 0.0) or 0.0)
        prior_avg_price = float(getattr(order, "avg_fill_price", 0.0) or 0.0)
        raw_exec = getattr(order, "execution_records", None)
        has_records = raw_exec is not None and str(raw_exec).strip() != ""

        exec_list: List[Dict[str, Any]] = []
        if has_records:
            try:
                parsed_execs = json.loads(raw_exec) if isinstance(raw_exec, str) else raw_exec
                if isinstance(parsed_execs, list):
                    exec_list = parsed_execs
                else:
                    raise ValueError("Execution records payload is not a list")
            except Exception as e:
                raise HTTPException(
                    status_code=500,
                    detail=f"CORRUPT_EXECUTION_RECORDS: Order {order.client_order_id} has unparseable execution records: {e}",
                )
        elif prior_filled_qty > 0:
            # FIX 1 (P1): Derive legacy execution fee and chronology ONLY from server-trusted data
            is_verified, verified_fee, _, verify_reason = verify_legacy_fee_provenance(
                order=order,
                total_qty=prior_filled_qty,
                min_fee=0.20,
                fee_per_share=0.005,
            )
            if not is_verified:
                raise HTTPException(
                    status_code=400,
                    detail=f"UNVERIFIABLE_LEGACY_FEE: Cannot fill tranche on order {order.client_order_id} because legacy fee provenance cannot be established from server-trusted data: {verify_reason}",
                )

            created_dt = getattr(order, "created_at", None)
            updated_dt = getattr(order, "updated_at", None)
            exec_dt = updated_dt or created_dt or datetime.now(timezone.utc)
            if isinstance(exec_dt, str):
                try:
                    exec_dt = datetime.fromisoformat(exec_dt)
                except Exception:
                    exec_dt = datetime.now(timezone.utc)
            elif not isinstance(exec_dt, datetime):
                exec_dt = datetime.now(timezone.utc)
            if exec_dt.tzinfo is None:
                exec_dt = exec_dt.replace(tzinfo=timezone.utc)

            legacy_iso = exec_dt.isoformat()
            legacy_ns = int(exec_dt.timestamp() * 1e9)

            exec_list.append({
                "qty": prior_filled_qty,
                "price": prior_avg_price,
                "fee": verified_fee if verified_fee is not None else round(max(0.20, prior_filled_qty * 0.005), 2),
                "executed_at": legacy_iso,
                "exec_time_ns": legacy_ns,
                "seq": next(_global_exec_seq),
                "source": "legacy_backfill",
                "derived": True,
            })

        try:
            fill_res = process_paper_fill_tranche(
                order,
                tranche_qty=payload.tranche_qty,
                tranche_price=payload.tranche_price,
                fee_per_share=0.005,
                min_fee=0.20,
            )
            fee_usd = payload.fee_usd if payload.fee_usd is not None else fill_res.estimated_fee
            _apply_subledger_trade(
                db, cfg, "paper", order.symbol, order.side,
                payload.tranche_qty, payload.tranche_price, fee_usd,
                portfolio=portfolio
            )

            # Record individual execution metadata exclusively in server execution_records
            now_utc = datetime.now(timezone.utc)
            now_iso = now_utc.isoformat()
            now_ns = time.time_ns()
            seq = next(_global_exec_seq)
            exec_list.append({
                "qty": payload.tranche_qty,
                "price": payload.tranche_price,
                "fee": fee_usd,
                "executed_at": now_iso,
                "exec_time_ns": now_ns,
                "seq": seq,
            })
            order.execution_records = json.dumps(exec_list)
            order.cumulative_fee = round(sum(float(x.get("fee", 0.0)) for x in exec_list), 2)

            db.commit()
            db.refresh(order)
        except Exception:
            db.rollback()
            raise

        return {
            "status": "success",
            "client_order_id": order.client_order_id,
            "order_status": order.status,
            "tranche_qty": payload.tranche_qty,
            "tranche_price": payload.tranche_price,
            "tranche_fee": fee_usd,
            "total_filled_qty": float(order.filled_qty),
            "avg_fill_price": float(order.avg_fill_price) if order.avg_fill_price else None,
            "remaining_qty": fill_res.remaining_qty,
        }


# -------------------------------------------------------------
# §5 & §6. State-Based Price Alerts
# -------------------------------------------------------------
class CreateAlertRequest(BaseModel):
    symbol: str
    condition: str = Field(..., description=">= or <=")
    price: float = Field(..., gt=0)
    one_shot: bool = True
    expires_at: Optional[datetime] = None
    note: Optional[str] = None


def _optional_portfolio_selector(portfolio: Optional[str], x_muse_portfolio: Optional[str]) -> Optional[str]:
    """คืนค่า portfolio ที่ระบุมาอย่างชัดเจน (หรือ None หากไม่ได้ส่ง selector มา)"""
    raw = (portfolio or x_muse_portfolio or "").strip().lower()
    if not raw:
        return None
    import re
    if not re.match(r"^[a-zA-Z0-9_-]{2,50}$", raw):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid portfolio identifier '{raw}'. Portfolio names must be 2-50 alphanumeric characters, hyphens, or underscores."
        )
    return raw


def _fire_alert_event(db: Session, alert: MuseAlert, price_at_trigger: float) -> Optional[MuseAlertEvent]:
    """สร้าง MuseAlertEvent (ติด tag portfolio ของ alert) หากยังไม่มี event ที่ค้าง unacked อยู่"""
    existing_unacked = db.query(MuseAlertEvent).filter(
        MuseAlertEvent.alert_id == alert.id,
        MuseAlertEvent.acknowledged == False
    ).first()
    if existing_unacked:
        return None
    evt = MuseAlertEvent(
        portfolio=(alert.portfolio or "main"),
        alert_id=alert.id,
        symbol=alert.symbol,
        condition=alert.condition,
        target_price=float(alert.price),
        price_at_trigger=float(price_at_trigger),
        triggered_at=datetime.now(timezone.utc),
        acknowledged=False
    )
    db.add(evt)
    if alert.one_shot:
        alert.active = False
    return evt


def _serialize_alert_event(e: MuseAlertEvent) -> dict:
    return {
        "id": e.id,
        "event_id": e.id,
        "alert_id": e.alert_id,
        "portfolio": (getattr(e, "portfolio", None) or "main"),
        "symbol": e.symbol,
        "condition": e.condition,
        "target_price": float(e.target_price),
        "price_at_trigger": float(e.price_at_trigger),
        "triggered_price": float(e.price_at_trigger),
        "triggered_at": e.triggered_at.isoformat() if e.triggered_at else None,
        "created_at": e.triggered_at.isoformat() if e.triggered_at else None,
        "acknowledged": e.acknowledged
    }


@router.post("/alerts")
def create_muse_alert(
    payload: CreateAlertRequest,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/alerts
    สร้างเงื่อนไขเฝ้าราคาแบบ State ลงฐานข้อมูลถาวร (ผูกกับ portfolio ที่เลือก)
    หากราคาปัจจุบันเข้าเงื่อนไขอยู่แล้ว จะ trigger ทันที (ไม่ต้องรอรอบ background 60 วินาที)
    """
    cond = payload.condition.strip()
    if cond not in (">=", "<="):
        raise HTTPException(status_code=400, detail="Condition must be '>=' or '<='")

    alert = MuseAlert(
        portfolio=portfolio,
        symbol=payload.symbol.strip().upper(),
        condition=cond,
        price=payload.price,
        active=True,
        one_shot=payload.one_shot,
        expires_at=payload.expires_at,
        note=payload.note
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)

    immediate_event_id = None
    try:
        px = get_current_price(alert.symbol)
        target = float(alert.price)
        if px > 0 and ((cond == ">=" and px >= target) or (cond == "<=" and px <= target)):
            evt = _fire_alert_event(db, alert, px)
            db.commit()
            if evt is not None:
                db.refresh(evt)
                immediate_event_id = evt.id
    except Exception as exc:
        db.rollback()
        print(f"! Immediate alert check failed for alert {alert.id}: {exc}")

    resp = {"status": "success", "alert_id": alert.id, "message": f"Alert created for {alert.symbol} {alert.condition} ${alert.price}"}
    if immediate_event_id is not None:
        resp["triggered_immediately"] = True
        resp["event_id"] = immediate_event_id
    if portfolio == "playground":
        resp["portfolio"] = "playground"
    return resp


@router.post("/alerts/{alert_id}/trigger")
def force_trigger_muse_alert(
    alert_id: int,
    portfolio: str = Depends(_authorize_pf_write),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/alerts/{alert_id}/trigger
    บังคับ trigger alert ทันที (สำหรับทดสอบ pipeline ของ hook/alerts) — ใช้ได้เฉพาะ alert ใน portfolio ที่เลือก
    """
    alert = db.query(MuseAlert).filter(MuseAlert.id == alert_id, MuseAlert.portfolio == portfolio).first()
    if not alert:
        if _resolve_principal(auth_role, db).is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Alert unavailable")
        raise HTTPException(status_code=404, detail="Alert not found in this portfolio")
    px = get_current_price(alert.symbol) or float(alert.price)
    evt = _fire_alert_event(db, alert, px)
    db.commit()
    if evt is None:
        return {"status": "success", "message": "Alert already has an unacknowledged event", "portfolio": portfolio}
    db.refresh(evt)
    return {"status": "success", "event": _serialize_alert_event(evt), "portfolio": portfolio}


@router.get("/alerts")
def list_muse_alerts(
    request: Request,
    active_only: bool = True,
    portfolio: Optional[str] = Query(None, description="Portfolio selector: 'main' or 'playground'"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/alerts
    ดูรายการ Alert ที่ตั้งไว้ทั้งหมด
    - ระบุ selector -> เฉพาะ portfolio นั้น
    - ไม่ระบุ selector: Alert Read token / Owner Read เห็นทุก portfolio ส่วนตัวที่ไม่ใช่ Beta (ติด tag "portfolio"), token อื่นเห็นเฉพาะ main
    """
    principal = _resolve_principal(auth_role, db, request=request)
    pf = _optional_portfolio_selector(portfolio, x_muse_portfolio)
    q = db.query(MuseAlert)
    if pf:
        authorize_portfolio_access(db, principal, pf, required_scope=SCOPE_AGENT_READ, require_write=False)
        q = q.filter(MuseAlert.portfolio == pf)
    elif principal.is_beta:
        if not principal.has_scope(SCOPE_AGENT_READ):
            raise HTTPException(status_code=403, detail=f"Forbidden: Credential lacks required scope '{SCOPE_AGENT_READ}'")
        owned = get_beta_owned_portfolio_set(db, principal.user_id)
        if not owned:
            return {"status": "success", "count": 0, "alerts": []}
        q = q.filter(MuseAlert.portfolio.in_(owned))
    elif auth_role != Role.MUSE_READ:
        q = q.filter(MuseAlert.portfolio == "main")
    else:
        beta_pfs = get_all_beta_registered_portfolios(db)
        if beta_pfs:
            q = q.filter(~MuseAlert.portfolio.in_(beta_pfs))
    if active_only:
        q = q.filter(MuseAlert.active == True)
    alerts = q.order_by(desc(MuseAlert.created_at)).all()
    return {
        "status": "success",
        "count": len(alerts),
        "alerts": [{
            "id": a.id,
            "portfolio": a.portfolio or "main",
            "symbol": a.symbol,
            "condition": a.condition,
            "price": float(a.price),
            "active": a.active,
            "one_shot": a.one_shot,
            "note": a.note,
            "created_at": a.created_at.isoformat() if a.created_at else None
        } for a in alerts]
    }


@router.delete("/alerts/{alert_id}")
def delete_muse_alert(
    alert_id: int,
    request: Request,
    portfolio: Optional[str] = Query(None, description="Portfolio selector: 'main' or 'playground'"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    DELETE /api/muse/alerts/{id}
    ปิดหรือลบ Alert (หากระบุ selector ต้องตรงกับ portfolio ของ alert)
    """
    principal = _resolve_principal(auth_role, db, request=request)
    if principal.is_beta and not principal.has_scope(SCOPE_PAPER_EXECUTE):
        raise HTTPException(status_code=403, detail=f"Forbidden: Credential lacks required scope '{SCOPE_PAPER_EXECUTE}'")
    pf = _optional_portfolio_selector(portfolio, x_muse_portfolio)
    q = db.query(MuseAlert).filter(MuseAlert.id == alert_id)
    if pf:
        authorize_portfolio_access(db, principal, pf, required_scope=SCOPE_PAPER_EXECUTE, require_write=True)
        q = q.filter(MuseAlert.portfolio == pf)
    alert = q.first()
    if not alert:
        if principal.is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Alert unavailable")
        raise HTTPException(status_code=404, detail="Alert not found")
    if not pf:
        authorize_portfolio_access(db, principal, (alert.portfolio or "main"), required_scope=SCOPE_PAPER_EXECUTE, require_write=True)
    alert.active = False
    db.commit()
    return {"status": "success", "message": f"Alert {alert_id} deactivated", "portfolio": alert.portfolio or "main"}


@router.get("/alerts/triggered")
def get_triggered_alerts(
    request: Request,
    unacked: bool = Query(True, description="Only return unacknowledged events"),
    portfolio: Optional[str] = Query(None, description="Portfolio selector: 'main' or 'playground'"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db)
):
    """
    GET /api/muse/alerts/triggered?unacked=true
    ดึงรายการ Alert ที่ราคาชนเป้าหมายแล้วแต่ Muse ยังไม่ได้ Ack (ความเร็วสูงระดับมิลลิวินาทีสำหรับ Hook)
    - ระบุ selector -> เฉพาะ portfolio นั้น
    - ไม่ระบุ selector: Alert Read token / Owner Read เห็นทุก portfolio ส่วนตัวที่ไม่ใช่ Beta (ติด tag "portfolio"), token อื่นเห็นเฉพาะ main
    """
    principal = _resolve_principal(auth_role, db, request=request)
    pf = _optional_portfolio_selector(portfolio, x_muse_portfolio)
    q = db.query(MuseAlertEvent)
    if pf:
        authorize_portfolio_access(db, principal, pf, required_scope=SCOPE_AGENT_READ, require_write=False)
        q = q.filter(MuseAlertEvent.portfolio == pf)
    elif principal.is_beta:
        if not principal.has_scope(SCOPE_AGENT_READ):
            raise HTTPException(status_code=403, detail=f"Forbidden: Credential lacks required scope '{SCOPE_AGENT_READ}'")
        owned = get_beta_owned_portfolio_set(db, principal.user_id)
        if not owned:
            return {"status": "success", "count": 0, "triggered_events": []}
        q = q.filter(MuseAlertEvent.portfolio.in_(owned))
    elif auth_role != Role.MUSE_READ:
        q = q.filter(MuseAlertEvent.portfolio == "main")
    else:
        beta_pfs = get_all_beta_registered_portfolios(db)
        if beta_pfs:
            q = q.filter(~MuseAlertEvent.portfolio.in_(beta_pfs))
    if unacked:
        q = q.filter(MuseAlertEvent.acknowledged == False)
    events = q.order_by(desc(MuseAlertEvent.triggered_at)).limit(50).all()

    return {
        "status": "success",
        "count": len(events),
        "triggered_events": [_serialize_alert_event(e) for e in events]
    }


@router.post("/alerts/{event_id}/ack")
def acknowledge_alert(
    event_id: int,
    request: Request,
    portfolio: Optional[str] = Query(None, description="Portfolio selector: 'main' or 'playground'"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
    auth_role: Role = Depends(verify_muse_auth),
    db: Session = Depends(get_db)
):
    """
    POST /api/muse/alerts/{event_id}/ack
    Muse รับทราบเหตุการณ์แล้ว เพื่อไม่ให้ติดค้างใน unacked (มีผลเฉพาะ event นั้นใน portfolio ของมันเท่านั้น)
    """
    principal = _resolve_principal(auth_role, db, request=request)
    if principal.is_beta and not principal.has_scope(SCOPE_PAPER_EXECUTE):
        raise HTTPException(status_code=403, detail=f"Forbidden: Credential lacks required scope '{SCOPE_PAPER_EXECUTE}'")
    pf = _optional_portfolio_selector(portfolio, x_muse_portfolio)
    q = db.query(MuseAlertEvent).filter(MuseAlertEvent.id == event_id)
    if pf:
        authorize_portfolio_access(db, principal, pf, required_scope=SCOPE_PAPER_EXECUTE, require_write=True)
        q = q.filter(MuseAlertEvent.portfolio == pf)
    evt = q.first()
    if not evt:
        if principal.is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Alert event unavailable")
        raise HTTPException(status_code=404, detail="Alert event not found")
    if not pf:
        authorize_portfolio_access(db, principal, (evt.portfolio or "main"), required_scope=SCOPE_PAPER_EXECUTE, require_write=True)
    evt.acknowledged = True
    evt.acknowledged_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": "success", "message": f"Event {event_id} acknowledged by Muse", "portfolio": evt.portfolio or "main"}

# -------------------------------------------------------------
# §7. Extended Health Check (Authenticated Owner/Machine Diagnostics)
# -------------------------------------------------------------
@router.get("/health")
def muse_health_check(
    request: Request = None,
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db),
):
    """
    GET /api/muse/health
    เช็คความพร้อมระบบ: Database, Webull Broker, Quote Source และสถานะ Muse Config
    เมื่ออ่านผ่าน owner_google_read จะอ่านแบบ Read-Only เท่านั้น (ไม่อ่าน conf/token.txt ไม่เรียก Yahoo และไม่สร้าง Config Row)
    """
    is_owner_read = False
    is_machine_read_only = False
    if isinstance(auth_role, Role):
        principal = _resolve_principal(auth_role, db, request=request)
        if principal.is_beta:
            raise HTTPException(status_code=403, detail="Forbidden: Diagnostics unavailable for beta credentials")
        is_owner_read = principal.principal_type == "owner_google_read"
        is_machine_read_only = auth_role == Role.MUSE_READ

    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception as e:
        print(f"! DB Health Check error: {e}")
        db_ok = False

    if is_owner_read:
        token_info = {"connected": False, "expires_at": None, "status": "OWNER_READ_MASKED"}
        cached_spy = _PRICE_CACHE.get("SPY")
        quote_test_px = float(cached_spy.get("price") or 0.0) if isinstance(cached_spy, dict) else 0.0
    else:
        token_info = get_webull_token_info()
        if is_machine_read_only:
            cached_spy = _PRICE_CACHE.get("SPY")
            quote_test_px = float(cached_spy.get("price") or 0.0) if isinstance(cached_spy, dict) else 0.0
        else:
            quote_test_px = get_current_price("SPY")

    quote_source_ok = quote_test_px > 0

    if is_owner_read or is_machine_read_only:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == "main").first()
        pg_cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == "playground").first()
        muse_mode = cfg.mode if cfg else None
        trading_halted = bool(cfg.trading_halted) if cfg else False
        pg_halted = bool(pg_cfg.trading_halted) if pg_cfg else False
    else:
        cfg = get_muse_config(db)
        muse_mode = cfg.mode
        trading_halted = cfg.trading_halted
        pg_halted = bool(get_muse_config(db, portfolio="playground").trading_halted)

    return {
        "status": "healthy" if (db_ok and quote_source_ok) else "degraded",
        "db_ok": db_ok,
        "broker_ok": token_info["connected"],
        "webull_token_expires_at": token_info["expires_at"],
        "quote_source_ok": quote_source_ok,
        "latest_quote_sample": {"symbol": "SPY", "price": quote_test_px},
        "muse_mode": muse_mode,
        "trading_halted": trading_halted,
        "playground_trading_halted": pg_halted,
        "server_time": datetime.now(timezone.utc).isoformat()
    }
