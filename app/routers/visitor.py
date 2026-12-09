import secrets
from datetime import datetime, timezone, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Header, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import Role, verify_human_auth, verify_owner_read_or_human_auth
from app.database import SessionLocal, VisitorSession, VisitorPosition, VisitorOrder, MuseConfig, MusePosition, MuseNavSnapshot, StockTheme
from app.routers.muse import get_current_price

router = APIRouter(prefix="/api/v1/visitor", tags=["Visitor Sandbox (Safe Paper Trading)"])

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_visitor_session(x_visitor_token: Optional[str] = Header(None, alias="X-Visitor-Token"), db: Session = Depends(get_db)) -> VisitorSession:
    """ตรวจสอบความถูกต้องของ Visitor Token ชั่วคราว"""
    if not x_visitor_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Visitor-Token header. Please start a demo session first via POST /api/v1/visitor/session"
        )
    
    sess = db.query(VisitorSession).filter(VisitorSession.token == x_visitor_token).first()
    if not sess:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired visitor session token. Please create a new session."
        )
    
    now_utc = datetime.now(timezone.utc)
    exp = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
    if exp < now_utc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Visitor session expired. Please start a new session."
        )
    
    return sess

# -------------------------------------------------------------
# Schemas
# -------------------------------------------------------------
class CreateSessionRequest(BaseModel):
    nickname: Optional[str] = "Guest Trader"
    existing_token: Optional[str] = None

class SessionResponse(BaseModel):
    status: str = "success"
    visitor_token: str
    nickname: str
    virtual_cash_usd: float
    expires_at: str
    message: str

class VisitorOrderRequest(BaseModel):
    symbol: str = Field(..., examples=["NVDA"])
    side: str = Field(..., examples=["BUY"])  # "BUY" | "SELL"
    quantity: float = Field(..., gt=0, examples=[1.0])
    order_type: str = Field("MARKET", examples=["MARKET"])

# -------------------------------------------------------------
# Endpoints
# -------------------------------------------------------------
@router.post("/session", response_model=SessionResponse, dependencies=[Depends(verify_human_auth)])
def create_or_resume_session(req: CreateSessionRequest = CreateSessionRequest(), db: Session = Depends(get_db)):
    """
    สร้างหรือกู้คืน Session จำลองการเทรดสำหรับผู้เข้าชม (Virtual $10,000 USD)
    อายุการใช้งาน 24 ชั่วโมง ข้อมูลแยกจากบัญชีจริงโดยสิ้นเชิง
    """
    now = datetime.now(timezone.utc)
    
    # หากส่ง existing_token มาและยังไม่หมดอายุ ให้ใช้ session เดิม
    if req.existing_token:
        existing = db.query(VisitorSession).filter(VisitorSession.token == req.existing_token).first()
        if existing:
            exp = existing.expires_at if existing.expires_at.tzinfo else existing.expires_at.replace(tzinfo=timezone.utc)
            if exp > now:
                return SessionResponse(
                    visitor_token=existing.token,
                    nickname=existing.nickname,
                    virtual_cash_usd=float(existing.virtual_cash_usd),
                    expires_at=exp.isoformat(),
                    message="Resumed existing sandbox session"
                )

    new_token = f"vst_{secrets.token_hex(16)}"
    expires_at = now + timedelta(hours=24)
    session = VisitorSession(
        token=new_token,
        nickname=req.nickname or "Guest Trader",
        virtual_cash_usd=10000.00,
        created_at=now,
        expires_at=expires_at
    )
    db.add(session)
    db.commit()
    db.refresh(session)

    return SessionResponse(
        visitor_token=session.token,
        nickname=session.nickname,
        virtual_cash_usd=float(session.virtual_cash_usd),
        expires_at=expires_at.isoformat(),
        message="Created new sandbox demo session with $10,000.00 virtual cash"
    )

@router.get("/portfolio")
def get_visitor_portfolio(
    request: Request,
    _auth_role: Role = Depends(verify_owner_read_or_human_auth),
    sess: VisitorSession = Depends(get_visitor_session),
    db: Session = Depends(get_db),
):
    """
    ดึงข้อมูลพอร์ตจำลองของ Visitor พร้อมราคาสด ณ ปัจจุบัน และกำไรขาดทุนเสมือน
    """
    positions = db.query(VisitorPosition).filter(VisitorPosition.session_id == sess.id).all()
    principal = getattr(getattr(request, "state", None), "auth_principal", None)
    is_owner_read = getattr(principal, "principal_type", "") == "owner_google_read"
    
    holdings = []
    total_positions_market_value = 0.0
    total_cost_value = 0.0

    for pos in positions:
        qty = float(pos.quantity)
        if qty <= 0:
            continue
        avg_cost = float(pos.avg_cost)
        current_px = avg_cost if is_owner_read else get_current_price(pos.symbol)
        if current_px <= 0:
            current_px = avg_cost  # Fallback to cost if quote unavailable
            
        mkt_val = qty * current_px
        cost_val = qty * avg_cost
        unrealized = mkt_val - cost_val
        pnl_pct = (unrealized / cost_val * 100.0) if cost_val > 0 else 0.0

        total_positions_market_value += mkt_val
        total_cost_value += cost_val

        holdings.append({
            "symbol": pos.symbol,
            "quantity": qty,
            "avg_cost": avg_cost,
            "current_price": current_px,
            "market_value_usd": round(mkt_val, 2),
            "unrealized_pnl_usd": round(unrealized, 2),
            "pnl_percent": round(pnl_pct, 2)
        })

    virtual_cash = float(sess.virtual_cash_usd)
    total_nav = virtual_cash + total_positions_market_value
    total_unrealized = total_positions_market_value - total_cost_value

    return {
        "status": "success",
        "visitor_nickname": sess.nickname,
        "virtual_cash_usd": round(virtual_cash, 2),
        "positions_market_value_usd": round(total_positions_market_value, 2),
        "total_nav_usd": round(total_nav, 2),
        "total_unrealized_pnl_usd": round(total_unrealized, 2),
        "holdings_count": len(holdings),
        "holdings": holdings
    }

@router.post("/order", dependencies=[Depends(verify_human_auth)])
def place_visitor_order(
    req: VisitorOrderRequest,
    sess: VisitorSession = Depends(get_visitor_session),
    db: Session = Depends(get_db)
):
    """
    ส่งคำสั่งซื้อขายจำลอง (Paper Execution)
    จับคู่กับราคาตลาดจริง แต่ไม่ส่งคำสั่งเข้า Webull และไม่ใช้เงินจริง 100%
    """
    sym = req.symbol.strip().upper()
    side = req.side.strip().upper()
    if side not in ["BUY", "SELL"]:
        raise HTTPException(status_code=400, detail="Side must be 'BUY' or 'SELL'")

    qty = float(req.quantity)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be greater than 0")

    # ดึงราคาตลาดจริง
    current_px = get_current_price(sym)
    if current_px <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to retrieve real-time market quote for symbol '{sym}'. Please check symbol spelling."
        )

    now = datetime.now(timezone.utc)
    total_usd = round(qty * current_px, 2)
    current_cash = float(sess.virtual_cash_usd)

    if side == "BUY":
        if current_cash < total_usd:
            # บันทึกประวัติการปฏิเสธ
            rejected_order = VisitorOrder(
                session_id=sess.id,
                symbol=sym,
                side="BUY",
                order_type=req.order_type,
                quantity=qty,
                price=current_px,
                total_usd=total_usd,
                status="REJECTED",
                rejection_reason=f"Insufficient virtual cash (Required ${total_usd:.2f}, Available ${current_cash:.2f})",
                created_at=now
            )
            db.add(rejected_order)
            db.commit()
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient virtual cash. Order requires ${total_usd:.2f}, but your virtual balance is ${current_cash:.2f}."
            )

        # หักเงินจำลอง
        sess.virtual_cash_usd = current_cash - total_usd

        # ปรับปรุงตำแหน่งถือครอง
        pos = db.query(VisitorPosition).filter(
            VisitorPosition.session_id == sess.id,
            VisitorPosition.symbol == sym
        ).first()

        if pos:
            old_qty = float(pos.quantity)
            old_cost = float(pos.avg_cost)
            new_qty = old_qty + qty
            new_avg_cost = ((old_qty * old_cost) + total_usd) / new_qty
            pos.quantity = new_qty
            pos.avg_cost = new_avg_cost
            pos.updated_at = now
        else:
            new_pos = VisitorPosition(
                session_id=sess.id,
                symbol=sym,
                quantity=qty,
                avg_cost=current_px,
                currency="USD",
                updated_at=now
            )
            db.add(new_pos)

    elif side == "SELL":
        pos = db.query(VisitorPosition).filter(
            VisitorPosition.session_id == sess.id,
            VisitorPosition.symbol == sym
        ).first()

        current_held = float(pos.quantity) if pos else 0.0
        if not pos or current_held < qty:
            rejected_order = VisitorOrder(
                session_id=sess.id,
                symbol=sym,
                side="SELL",
                order_type=req.order_type,
                quantity=qty,
                price=current_px,
                total_usd=total_usd,
                status="REJECTED",
                rejection_reason=f"Insufficient position (Requested {qty}, Held {current_held})",
                created_at=now
            )
            db.add(rejected_order)
            db.commit()
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient position to sell. You currently hold {current_held} shares of {sym}."
            )

        # เพิ่มเงินจากการขาย
        sess.virtual_cash_usd = current_cash + total_usd

        # ลดหรือลบตำแหน่งถือครอง
        if current_held <= qty:
            db.delete(pos)
        else:
            pos.quantity = current_held - qty
            pos.updated_at = now

    # บันทึกประวัติออเดอร์สำเร็จ
    filled_order = VisitorOrder(
        session_id=sess.id,
        symbol=sym,
        side=side,
        order_type=req.order_type,
        quantity=qty,
        price=current_px,
        total_usd=total_usd,
        status="FILLED",
        created_at=now
    )
    db.add(filled_order)
    db.commit()

    return {
        "status": "FILLED",
        "order_id": filled_order.id,
        "symbol": sym,
        "side": side,
        "quantity": qty,
        "fill_price": current_px,
        "total_usd": total_usd,
        "remaining_virtual_cash": round(float(sess.virtual_cash_usd), 2),
        "message": f"Successfully simulated {side} {qty} shares of {sym} at ${current_px:.2f} (Zero real money used)"
    }

@router.get("/orders", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_visitor_orders(sess: VisitorSession = Depends(get_visitor_session), db: Session = Depends(get_db)):
    """ดึงประวัติคำสั่งซื้อขายจำลองของผู้เข้าชม"""
    orders = db.query(VisitorOrder).filter(VisitorOrder.session_id == sess.id).order_by(VisitorOrder.created_at.desc()).limit(50).all()
    return {
        "status": "success",
        "total_orders": len(orders),
        "orders": [
            {
                "id": o.id,
                "symbol": o.symbol,
                "side": o.side,
                "order_type": o.order_type,
                "quantity": float(o.quantity),
                "price": float(o.price),
                "total_usd": float(o.total_usd),
                "status": o.status,
                "rejection_reason": o.rejection_reason,
                "created_at": o.created_at.isoformat() if o.created_at else None
            }
            for o in orders
        ]
    }

@router.post("/reset", dependencies=[Depends(verify_human_auth)])
def reset_visitor_sandbox(sess: VisitorSession = Depends(get_visitor_session), db: Session = Depends(get_db)):
    """รีเซ็ตพอร์ตจำลองของ Visitor กลับเป็นเงินสด $10,000.00 และล้างประวัติการถือครอง"""
    db.query(VisitorPosition).filter(VisitorPosition.session_id == sess.id).delete()
    db.query(VisitorOrder).filter(VisitorOrder.session_id == sess.id).delete()
    sess.virtual_cash_usd = 10000.00
    db.commit()
    return {
        "status": "success",
        "virtual_cash_usd": 10000.00,
        "message": "Visitor sandbox portfolio has been reset to initial $10,000.00 virtual cash."
    }

@router.get("/ai-status", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_public_ai_status(db: Session = Depends(get_db)):
    """
    ข้อมูลสถานะ AI Muse สำหรับผู้เข้าชมทั่วไป (Safe & Read-Only)
    ไม่เปิดเผยเลขบัญชีหรือข้อมูลความลับ
    """
    from app.routers.muse import get_market_session_info
    from app.database import list_all_muse_portfolios
    mkt = get_market_session_info()
    cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == "main").first()
    recent_navs = db.query(MuseNavSnapshot).filter(
        MuseNavSnapshot.portfolio == "main"
    ).order_by(MuseNavSnapshot.created_at.desc()).limit(20).all()
    themes = db.query(StockTheme).limit(20).all()

    from app.services.beta_ownership import get_all_beta_registered_portfolios
    # Public-safe summary ของทุก portfolio (ไม่มีเลขบัญชี/ความลับ) — ใช้ราคาล่าสุดที่บันทึกใน DB (ไม่ยิง network)
    beta_registered = get_all_beta_registered_portfolios(db)
    all_pfs = [p for p in list_all_muse_portfolios(db) if p not in beta_registered]
    portfolios_summary = {}
    for pf in all_pfs:
        label = "Muse Main" if pf == "main" else ("Muse Playground" if pf == "playground" else f"Sub-Portfolio ({pf})")
        try:
            pcfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
            if pcfg is None:
                continue
            pmode = "paper" if pf != "main" else pcfg.mode
            pcash = float(pcfg.live_allocated_cash_usd or 0.0) if pmode == "live" else float(pcfg.paper_cash_usd or 0.0)
            ppos = db.query(MusePosition).filter(
                MusePosition.portfolio == pf,
                MusePosition.mode == pmode,
                MusePosition.quantity > 1e-6
            ).all()
            pmv = sum(float(p.quantity) * float(p.last_price or p.avg_cost or 0.0) for p in ppos)
            pnav = round(pcash + pmv, 2)
            phwm = float(pcfg.live_high_water_mark_usd or 0.0) if pmode == "live" else float(pcfg.paper_high_water_mark_usd or 10000.0)
            phwm = max(phwm, pnav)
            portfolios_summary[pf] = {
                "label": label,
                "mode": pmode,
                "trading_halted": bool(pcfg.trading_halted),
                "nav_usd": pnav,
                "cash_usd": round(pcash, 2),
                "positions_count": len(ppos),
                "high_water_mark_usd": round(phwm, 2),
                "drawdown_pct": round(((phwm - pnav) / phwm) * 100, 2) if phwm > 0 and pnav > 0 else 0.0
            }
        except Exception as exc:
            db.rollback()
            portfolios_summary[pf] = {"label": label, "error": str(exc)}

    return {
        "status": "success",
        "ai_engine": "Muse Autonomous Trader (Variant B)",
        "mode": cfg.mode if cfg else "paper",
        "trading_halted": bool(cfg.trading_halted) if cfg else False,
        "market_session": mkt.get("session", "UNKNOWN"),
        "is_market_open": mkt.get("is_open", False),
        "portfolios": portfolios_summary,
        "nav_history_points": [
            {
                "timestamp": n.created_at.isoformat() if n.created_at else None,
                "nav_usd": float(n.total_nav_usd),
                "drawdown_pct": float(n.drawdown_pct)
            }
            for n in reversed(recent_navs)
        ],
        "active_themes_sample": [
            {"symbol": t.symbol, "theme": t.theme}
            for t in themes
        ]
    }
