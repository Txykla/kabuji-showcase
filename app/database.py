import os
import asyncio
import time
from typing import Optional, List
from datetime import datetime, timezone
from dotenv import load_dotenv

def utc_now():
    return datetime.now(timezone.utc)
from google import genai
from google.genai import types
from google.genai import errors
from sqlalchemy import create_engine, Column, BigInteger, Integer, Boolean, String, Numeric, DateTime, ForeignKey, ForeignKeyConstraint, Text, UniqueConstraint, text
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from app.dashboard_workspace import load_shared_environment

_ENV_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if load_shared_environment():
    load_dotenv(_ENV_PATH, override=False)

# แคชเก็บธีมของหุ้นเพื่อป้องกันการยิง API ซ้ำสำหรับหุ้นตัวเดิม
THEME_CACHE = {}

# ตัวแปรควบคุมอัตราการเรียก API สำหรับ Free Tier (5 RPM = 1 Request ทุก 12 วินาที)

DATABASE_URL = os.getenv("DATABASE_URL", "")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL must be configured explicitly")
if os.getenv("APP_ENV", "development").lower() == "test" and DATABASE_URL != "sqlite://":
    from app.test_database_guard import is_owned_target
    if not is_owned_target(DATABASE_URL):
        raise RuntimeError("Test mode permits only the isolated in-memory SQLite target or a verified scratch target")
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

if os.getenv("APP_ENV", "development").lower() == "test" and DATABASE_URL == "sqlite://":
    from sqlalchemy.pool import StaticPool
    engine = create_engine(DATABASE_URL, poolclass=StaticPool, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
Base = declarative_base()

class ApiTokenVault(Base):
    __tablename__ = "api_token_vault"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    service_name = Column(String(50), unique=True, nullable=False)
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utc_now)

class AccountCashFlow(Base):
    """External account funding, separate from trades and internal FX exchanges."""
    __tablename__ = "account_cash_flows"
    __table_args__ = (
        UniqueConstraint("account_id", "idempotency_key", name="uq_account_cash_flow_key"),
    )
    id = Column(String(36), primary_key=True)
    account_id = Column(String(50), nullable=False)
    idempotency_key = Column(String(64), nullable=False)
    kind = Column(String(10), nullable=False)
    currency = Column(String(3), nullable=False)
    amount = Column(Numeric(15, 2), nullable=False)
    fx_rate = Column(Numeric(18, 8), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    note = Column(String(250), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    voided_at = Column(DateTime(timezone=True), nullable=True)


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    account_id = Column(String(50), nullable=False)
    total_market_value = Column(Numeric(15, 2), nullable=False)
    total_cash_balance = Column(Numeric(15, 2), nullable=False)
    total_unrealized_pnl = Column(Numeric(15, 2), nullable=False)
    currency = Column(String(10), default="THB")
    recorded_at = Column(DateTime(timezone=True), default=utc_now)
    positions = relationship("PositionRecord", back_populates="snapshot", cascade="all, delete-orphan")

class PositionRecord(Base):
    __tablename__ = "position_records"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    snapshot_id = Column(BigInteger().with_variant(Integer, "sqlite"), ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"))
    position_id = Column(String(64))
    symbol = Column(String(20), nullable=False)
    instrument_type = Column(String(20), default="EQUITY")
    currency = Column(String(10), nullable=False)
    quantity = Column(Numeric(16, 6), nullable=False)
    cost_price = Column(Numeric(12, 4), nullable=False)
    last_price = Column(Numeric(12, 4), nullable=False)
    market_value = Column(Numeric(15, 2), nullable=False)
    unrealized_pnl = Column(Numeric(15, 2), nullable=False)
    investment_theme = Column(String(50), default="General")
    snapshot = relationship("PortfolioSnapshot", back_populates="positions")

class OrderHistory(Base):
    __tablename__ = "order_history"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    account_id = Column(String(50), nullable=False)
    order_id = Column(String(100), unique=True, nullable=False)
    symbol = Column(String(20), nullable=False)
    side = Column(String(10), nullable=False)
    order_type = Column(String(20), nullable=False)
    price = Column(Numeric(12, 4))
    quantity = Column(Numeric(16, 6), nullable=False)
    status = Column(String(30), nullable=False)
    executed_at = Column(DateTime(timezone=True), default=utc_now)

class StockTheme(Base):
    __tablename__ = "stock_themes"
    symbol = Column(String(20), primary_key=True, index=True)
    theme = Column(String(50), nullable=False)
    source = Column(String(30), default="GEMINI")
    updated_at = Column(DateTime(timezone=True), default=utc_now)

# -------------------------------------------------------------
# ตารางสำหรับ Muse Agentic AI (สภาพแวดล้อมเทรดแยกอิสระ + รองรับหลาย Portfolio เช่น main / playground)
# -------------------------------------------------------------
class MuseConfig(Base):
    __tablename__ = "muse_config"
    id = Column(Integer, primary_key=True)
    portfolio = Column(String(50), default="main", nullable=False, unique=True, index=True)  # "main" | "playground" | custom sub-portfolio
    mode = Column(String(10), default="paper", nullable=False)  # "paper" | "live"
    trading_halted = Column(Boolean, default=False, nullable=False)  # Kill switch
    paper_cash_usd = Column(Numeric(15, 2), default=10000.00, nullable=False)
    live_allocated_cash_usd = Column(Numeric(15, 2), default=0.00, nullable=False)
    max_positions = Column(Integer, default=10, nullable=False)  # Variant B monthly top-10
    max_position_pct_nav = Column(Numeric(5, 2), default=12.00, nullable=False)  # ~10% target with buffer
    max_total_invested_pct = Column(Numeric(5, 2), default=100.00, nullable=False)
    max_order_usd = Column(Numeric(15, 2), default=500.00, nullable=False)
    max_daily_turnover_usd = Column(Numeric(15, 2), default=2000.00, nullable=False)
    max_drawdown_pct = Column(Numeric(5, 2), default=0.00, nullable=False)  # 0.00 = Disabled (Track Only, Variant B compatible)
    paper_high_water_mark_usd = Column(Numeric(15, 2), default=10000.00, nullable=False)
    live_high_water_mark_usd = Column(Numeric(15, 2), default=0.00, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

class MusePosition(Base):
    __tablename__ = "muse_positions"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    mode = Column(String(10), default="paper", nullable=False, index=True)  # "paper" | "live"
    symbol = Column(String(20), nullable=False, index=True)
    quantity = Column(Numeric(16, 6), nullable=False, default=0.0)
    avg_cost = Column(Numeric(12, 4), nullable=False, default=0.0)
    last_price = Column(Numeric(12, 4), nullable=False, default=0.0)
    market_value = Column(Numeric(15, 2), nullable=False, default=0.0)
    unrealized_pnl = Column(Numeric(15, 2), nullable=False, default=0.0)
    currency = Column(String(10), default="USD", nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

class MuseOrder(Base):
    __tablename__ = "muse_orders"
    __table_args__ = (
        UniqueConstraint("portfolio", "client_order_id", name="uq_muse_orders_portfolio_client_id"),
    )
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    client_order_id = Column(String(100), nullable=False, index=True)  # Mandatory Idempotency Key (scoped per portfolio)
    broker_order_id = Column(String(100), nullable=True, index=True)
    mode = Column(String(10), default="paper", nullable=False, index=True)  # "paper" | "live"
    symbol = Column(String(20), nullable=False, index=True)
    side = Column(String(10), nullable=False)  # "BUY" | "SELL"
    order_type = Column(String(20), nullable=False, default="LIMIT")  # "LIMIT" | "MARKET"
    limit_price = Column(Numeric(12, 4), nullable=True)
    quantity = Column(Numeric(16, 6), nullable=False)
    filled_qty = Column(Numeric(16, 6), default=0.0, nullable=False)
    avg_fill_price = Column(Numeric(12, 4), nullable=True)
    status = Column(String(30), nullable=False, default="PENDING", index=True)  # PENDING, SUBMITTED, FILLED, CANCELLED, REJECTED
    reason = Column(Text, nullable=False)  # Mandatory reason as per §3 (e.g. "rebalance_2026-11", "spy_gate_exit")
    signal_snapshot = Column(Text, nullable=True)  # JSON audit of signals used for decision
    execution_records = Column(Text, nullable=True)  # Server-governed execution records for subledger audit/replay
    initiated_by = Column(String(20), default="muse", nullable=False)  # "muse" | "user"
    created_at = Column(DateTime(timezone=True), default=utc_now, index=True)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    cumulative_fee = None  # Class-level attribute for server fee provenance / in-memory compatibility

class MuseAlert(Base):
    __tablename__ = "muse_alerts"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    symbol = Column(String(20), nullable=False, index=True)
    condition = Column(String(10), nullable=False)  # ">=" | "<="
    price = Column(Numeric(12, 4), nullable=False)
    active = Column(Boolean, default=True, nullable=False, index=True)
    one_shot = Column(Boolean, default=True, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)

class MuseAlertEvent(Base):
    __tablename__ = "muse_alert_events"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    alert_id = Column(BigInteger, ForeignKey("muse_alerts.id", ondelete="SET NULL"), nullable=True)
    symbol = Column(String(20), nullable=False, index=True)
    condition = Column(String(30), nullable=False)
    target_price = Column(Numeric(12, 4), nullable=False)
    price_at_trigger = Column(Numeric(12, 4), nullable=False)
    triggered_at = Column(DateTime(timezone=True), default=utc_now, index=True)
    acknowledged = Column(Boolean, default=False, nullable=False, index=True)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)

class MuseNavSnapshot(Base):
    __tablename__ = "muse_nav_snapshots"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    mode = Column(String(10), default="paper", nullable=False, index=True)  # "paper" | "live"
    cash_usd = Column(Numeric(15, 2), nullable=False)
    positions_market_value = Column(Numeric(15, 2), nullable=False)
    total_nav_usd = Column(Numeric(15, 2), nullable=False)
    unrealized_pnl_usd = Column(Numeric(15, 2), default=0.0, nullable=False)
    high_water_mark_usd = Column(Numeric(15, 2), nullable=False)
    drawdown_pct = Column(Numeric(5, 2), default=0.0, nullable=False)
    positions_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, index=True)

class MuseOrderPreview(Base):
    __tablename__ = "muse_order_previews"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    portfolio = Column(String(50), default="main", nullable=False, index=True)  # "main" | "playground" | custom sub-portfolio
    preview_id = Column(String(64), unique=True, nullable=False, index=True)
    mode = Column(String(10), nullable=False, index=True)  # "paper" | "live"
    client_order_id = Column(String(100), nullable=False, index=True)
    symbol = Column(String(20), nullable=False)
    side = Column(String(10), nullable=False)
    quantity = Column(Numeric(16, 6), nullable=False)
    order_type = Column(String(20), nullable=False)
    limit_price = Column(Numeric(12, 4), nullable=True)
    params_hash = Column(String(64), nullable=False)
    status = Column(String(20), default="ISSUED", nullable=False, index=True)  # "ISSUED" | "CONSUMED"
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)

# -------------------------------------------------------------
# ตารางสำหรับ Visitor Sandbox (การจำลองการเทรดสำหรับผู้เข้าชมเว็บ)
# แยกขาดจากพอร์ตจริงและตารางของ Muse 100%
# -------------------------------------------------------------
class VisitorSession(Base):
    __tablename__ = "visitor_sessions"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    token = Column(String(64), unique=True, nullable=False, index=True)
    nickname = Column(String(50), default="Guest Trader", nullable=False)
    virtual_cash_usd = Column(Numeric(15, 2), default=10000.00, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    positions = relationship("VisitorPosition", back_populates="session", cascade="all, delete-orphan")
    orders = relationship("VisitorOrder", back_populates="session", cascade="all, delete-orphan")

class VisitorPosition(Base):
    __tablename__ = "visitor_positions"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    session_id = Column(BigInteger().with_variant(Integer, "sqlite"), ForeignKey("visitor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    quantity = Column(Numeric(16, 6), default=0.0, nullable=False)
    avg_cost = Column(Numeric(12, 4), default=0.0, nullable=False)
    currency = Column(String(10), default="USD", nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    session = relationship("VisitorSession", back_populates="positions")

class VisitorOrder(Base):
    __tablename__ = "visitor_orders"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, index=True)
    session_id = Column(BigInteger().with_variant(Integer, "sqlite"), ForeignKey("visitor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    side = Column(String(10), nullable=False)  # "BUY" | "SELL"
    order_type = Column(String(20), default="MARKET", nullable=False)
    quantity = Column(Numeric(16, 6), nullable=False)
    price = Column(Numeric(12, 4), nullable=False)
    total_usd = Column(Numeric(15, 2), nullable=False)
    status = Column(String(20), default="FILLED", nullable=False)
    rejection_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    session = relationship("VisitorSession", back_populates="orders")

# -------------------------------------------------------------
# ตารางสำหรับ Personal Alpha: Autonomous Research Journal
# -------------------------------------------------------------
class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (
        UniqueConstraint("portfolio", "idempotency_key", name="uq_research_runs_portfolio_key"),
        UniqueConstraint("portfolio", "run_id", name="uq_research_runs_portfolio_run"),
    )
    run_id = Column(String(128), primary_key=True)
    idempotency_key = Column(String(128), nullable=False)
    portfolio = Column(String(128), nullable=False, index=True)
    status = Column(String(32), nullable=False)
    strategy_version = Column(String(128), nullable=True)
    rule_version = Column(String(128), nullable=True)
    scheduled_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    summary = Column(Text, nullable=True)
    error_summary = Column(Text, nullable=True)
    document_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

class ResearchDecision(Base):
    __tablename__ = "research_decisions"
    __table_args__ = (
        UniqueConstraint("portfolio", "idempotency_key", name="uq_research_decisions_portfolio_key"),
        ForeignKeyConstraint(
            ["portfolio", "run_id"],
            ["research_runs.portfolio", "research_runs.run_id"],
            name="fk_research_decisions_run",
            ondelete="RESTRICT",
        ),
    )
    decision_id = Column(String(128), primary_key=True)
    idempotency_key = Column(String(128), nullable=False)
    run_id = Column(String(128), nullable=False, index=True)
    portfolio = Column(String(128), nullable=False, index=True)
    action = Column(String(32), nullable=False)
    ticker = Column(String(128), nullable=True)
    thesis = Column(Text, nullable=True)
    rule_version = Column(String(128), nullable=True)
    source_ts = Column(DateTime(timezone=True), nullable=True)
    market_ts = Column(DateTime(timezone=True), nullable=True)
    observed_ts = Column(DateTime(timezone=True), nullable=True)
    order_ref = Column(String(128), nullable=True)
    source_urls_json = Column(Text, nullable=False, default="[]")
    document_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

def sync_postgres_sequences(db_engine=engine):
    """
    ซิงค์ค่า Auto-Increment Sequence (setval) ใน PostgreSQL ให้ตรงกับ MAX(id) ของทุกตาราง
    ป้องกันปัญหา UniqueViolation (duplicate key value violates unique constraint) หลัง Restore Backup
    """
    if "postgresql" not in str(db_engine.url):
        return
    tables_with_id = [
        "api_token_vault",
        "portfolio_snapshots",
        "position_records",
        "order_history",
        "muse_config",
        "muse_positions",
        "muse_orders",
        "muse_alerts",
        "muse_alert_events",
        "muse_nav_snapshots",
        "muse_order_previews",
        "visitor_sessions",
        "visitor_positions",
        "visitor_orders"
    ]
    try:
        with db_engine.connect() as conn:
            for tbl in tables_with_id:
                try:
                    conn.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), "
                        f"(SELECT COUNT(*) > 0 FROM {tbl}));"
                    ))
                except Exception:
                    pass
            conn.commit()
    except Exception:
        pass

import re

def initialize_database(db_engine=engine):
    """Explicit startup schema initialization; never executed on import."""
    Base.metadata.create_all(bind=db_engine)
    if db_engine.dialect.name != "postgresql":
        return
    engine = db_engine
    try:
        with engine.connect() as _conn:
            _conn.execute(text("ALTER TABLE muse_config ADD COLUMN IF NOT EXISTS max_drawdown_pct NUMERIC(5, 2) DEFAULT 0.00;"))
            _conn.execute(text("ALTER TABLE muse_config ADD COLUMN IF NOT EXISTS paper_high_water_mark_usd NUMERIC(15, 2) DEFAULT 10000.00;"))
            _conn.execute(text("ALTER TABLE muse_config ADD COLUMN IF NOT EXISTS live_high_water_mark_usd NUMERIC(15, 2) DEFAULT 0.00;"))
            _conn.execute(text("ALTER TABLE muse_config ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_positions ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_orders ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_orders ADD COLUMN IF NOT EXISTS execution_records TEXT;"))
            _conn.execute(text("ALTER TABLE muse_alerts ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_alert_events ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_nav_snapshots ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))
            _conn.execute(text("ALTER TABLE muse_order_previews ADD COLUMN IF NOT EXISTS portfolio VARCHAR(50) NOT NULL DEFAULT 'main';"))

            # ขยายความยาวของ portfolio เป็น VARCHAR(50) ใน PostgreSQL
            if "postgresql" in str(engine.url):
                try:
                    _conn.execute(text("ALTER TABLE muse_config ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_positions ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_orders ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_alerts ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_alert_events ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_alert_events ALTER COLUMN condition TYPE VARCHAR(30);"))
                    _conn.execute(text("ALTER TABLE muse_nav_snapshots ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                    _conn.execute(text("ALTER TABLE muse_order_previews ALTER COLUMN portfolio TYPE VARCHAR(50);"))
                except Exception:
                    pass
                _conn.execute(text("ALTER TABLE muse_orders DROP CONSTRAINT IF EXISTS muse_orders_client_order_id_key;"))
                _conn.execute(text("DROP INDEX IF EXISTS ix_muse_orders_client_order_id;"))
                _conn.execute(text("CREATE INDEX IF NOT EXISTS ix_muse_orders_client_order_id ON muse_orders (client_order_id);"))
                _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_muse_orders_portfolio_client_id ON muse_orders (portfolio, client_order_id);"))
                _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_muse_config_portfolio ON muse_config (portfolio);"))
                _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_research_runs_portfolio_key ON research_runs (portfolio, idempotency_key);"))
                _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_research_runs_portfolio_run ON research_runs (portfolio, run_id);"))
                _conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_research_decisions_portfolio_key ON research_decisions (portfolio, idempotency_key);"))
            _conn.commit()
    except Exception as exc:
        raise RuntimeError("Database migration failed") from exc
    sync_postgres_sequences(db_engine)

def sanitize_portfolio_slug(portfolio: Optional[str]) -> str:
    """แปลงและตรวจสอบชื่อ Portfolio Slug ให้ปลอดภัย (ตัวพิมพ์เล็ก, ตัวเลข, _ หรือ -)"""
    if not portfolio:
        return "main"
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", str(portfolio).strip().lower())
    if not cleaned or len(cleaned) < 2:
        return "main"
    return cleaned[:50]

def get_muse_config(db, portfolio: str = "main") -> MuseConfig:
    """
    ดึงหรือสร้างค่า Config เริ่มต้นสำหรับ Muse Trader แยกตาม Portfolio
    รองรับ Dynamic Sub-Portfolios โดยค้นหาตาม MuseConfig.portfolio เป็นคีย์หลักโดยตรง
    """
    pf = sanitize_portfolio_slug(portfolio)

    cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
    if not cfg:
        cfg = MuseConfig(
            portfolio=pf,
            mode="paper",
            trading_halted=False,
            paper_cash_usd=10000.00,
            live_allocated_cash_usd=0.00,
            max_positions=10,
            max_position_pct_nav=12.00,
            max_total_invested_pct=100.00,
            max_order_usd=500.00,
            max_daily_turnover_usd=2000.00,
            max_drawdown_pct=0.00,
            paper_high_water_mark_usd=10000.00,
            live_high_water_mark_usd=0.00
        )
        db.add(cfg)
        try:
            db.commit()
            db.refresh(cfg)
        except Exception:
            db.rollback()
            cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
    else:
        dirty = False
        if pf == "playground" and cfg.mode != "paper":
            cfg.mode = "paper"
            dirty = True
        if cfg.max_drawdown_pct is None:
            cfg.max_drawdown_pct = 0.00
            dirty = True
        if cfg.paper_high_water_mark_usd is None:
            cfg.paper_high_water_mark_usd = 10000.00
            dirty = True
        if cfg.live_high_water_mark_usd is None:
            cfg.live_high_water_mark_usd = 0.00
            dirty = True
        if dirty:
            try:
                db.commit()
            except Exception:
                db.rollback()
    return cfg

def list_all_muse_portfolios(db) -> List[str]:
    """คืนค่ารายชื่อ sub-portfolios ทั้งหมดในระบบ (รับประกันว่ามี 'main' และ 'playground' เสมอ)"""
    try:
        rows = db.query(MuseConfig.portfolio).distinct().all()
        found = {r[0] for r in rows if r and r[0]}
    except Exception:
        found = set()
    found.add("main")
    found.add("playground")
    others = sorted([p for p in found if p not in ("main", "playground")])
    return ["main", "playground"] + others

def delete_muse_portfolio(db, portfolio: str) -> bool:
    """ลบ sub-portfolio แบบกำหนดเอง (ไม่อนุญาตให้ลบ 'main' หรือ 'playground')"""
    pf = sanitize_portfolio_slug(portfolio)
    if pf in ("main", "playground"):
        return False

    db.query(MusePosition).filter(MusePosition.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseOrder).filter(MuseOrder.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseOrderPreview).filter(MuseOrderPreview.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseAlertEvent).filter(MuseAlertEvent.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseAlert).filter(MuseAlert.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseNavSnapshot).filter(MuseNavSnapshot.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseConfig).filter(MuseConfig.portfolio == pf).delete(synchronize_session=False)
    db.commit()
    return True

def reset_muse_paper_portfolio(db, portfolio: str, initial_cash: float = 10000.00) -> bool:
    """รีเซ็ต sub-portfolio (เฉพาะโหมด paper) เคลียร์ positions, orders, nav snapshots และตั้งเงินสดใหม่"""
    pf = sanitize_portfolio_slug(portfolio)
    cfg = get_muse_config(db, portfolio=pf)
    if cfg.mode == "live" and pf == "main":
        return False

    db.query(MusePosition).filter(MusePosition.portfolio == pf, MusePosition.mode == "paper").delete(synchronize_session=False)
    db.query(MuseOrder).filter(MuseOrder.portfolio == pf, MuseOrder.mode == "paper").delete(synchronize_session=False)
    db.query(MuseNavSnapshot).filter(MuseNavSnapshot.portfolio == pf, MuseNavSnapshot.mode == "paper").delete(synchronize_session=False)

    cfg.paper_cash_usd = initial_cash
    cfg.paper_high_water_mark_usd = initial_cash
    cfg.trading_halted = False
    cfg.updated_at = datetime.now(timezone.utc)
    db.commit()
    return True

import json

# ตารางธีมเริ่มต้นสำหรับหุ้นในพอร์ต เพื่อความแม่นยำและเป็น fallback เมื่อไม่มี API key
DEFAULT_THEME_MAP = {
    # Semiconductors & AI Hardware
    "AMAT": "Semiconductors & AI",
    "ARM": "Semiconductors & AI",
    "AVGO": "Semiconductors & AI",
    "MRVL": "Semiconductors & AI",
    "CBRS": "Semiconductors & AI",  # Cerebras Systems (AI Accelerators)
    "TSM": "Semiconductors & AI",
    "NVDA": "Semiconductors & AI",
    # AI Cloud & Infrastructure
    "CRWV": "AI Infrastructure",  # CoreWeave (AI Cloud Computing)
    "APLD": "AI Infrastructure",  # Applied Digital (HPC Data Centers)
    "IREN": "AI Infrastructure",  # Iris Energy (Data Centers / Clean Compute)
    "STRL": "AI Infrastructure",  # Sterling Infrastructure (Data Center E-Infrastructure)
    # Cloud & Enterprise Software
    "NOW": "Cloud & Software",    # ServiceNow
    "APP": "Cloud & Software",    # AppLovin
    "TCEHY": "Cloud & Software",  # Tencent
    "MSFT": "Cloud & Software",   # Microsoft
    "GOOGL": "Cloud & Software",  # Alphabet
    "GOOG": "Cloud & Software",   # Alphabet
    "AMZN": "Cloud & Software",   # Amazon
    "META": "AI & Digital Media", # Meta Platforms
    "AAPL": "Consumer Tech & AI", # Apple
    "TSLA": "Mobility & Tech",    # Tesla
    # Photonics & Optical Networking
    "FN": "Photonics & Telecom",   # Fabrinet (Advanced Optical Packaging)
    "FOTO": "Photonics & Telecom", # Tuttle Photonics ETF
    "LWLG": "Photonics & Telecom", # Lightwave Logic (Electro-optic Modulators)
    "NOK": "Photonics & Telecom",  # Nokia
    # Clean Energy, Power & Utilities
    "NEE": "Clean Energy & Utilities",  # NextEra Energy
    "VST": "Clean Energy & Utilities",  # Vistra Corp (Nuclear/Power for AI)
    "FRVO": "Clean Energy & Utilities", # Fervo Energy (Geothermal)
    # Space & Defense Tech
    "PL": "Space & Defense Tech",      # Planet Labs (Satellite Earth Observation)
    "RKLB23": "Space & Defense Tech",  # Rocket Lab DR
    "AXON": "Space & Defense Tech",    # Axon Enterprise (Defense / Public Safety)
    "ONDS": "Space & Defense Tech",    # Ondas Holdings (Defense Drones / Wireless)
    # Storage & Memory
    "WDC": "Storage & Hardware",       # Western Digital
    # Mobility & Consumer
    "UBER": "Mobility & Tech",         # Uber Technologies
    # Healthcare
    "NVO": "Healthcare",               # Novo Nordisk (GLP-1)
}

def classify_stock_theme(symbols: list[str], db_session=None) -> dict[str, str]:
    """จำแนกธีมหุ้นโดยใช้ Cache -> DEFAULT_THEME_MAP -> Neon DB -> Gemini API (gemini-3.8-flash) -> Groq"""
    unique_syms = list(set([s.strip().upper() for s in symbols if s and s.strip()]))
    uncached = [s for s in unique_syms if s not in THEME_CACHE]

    # 1. เช็คจาก DEFAULT_THEME_MAP ก่อน
    for s in list(uncached):
        if s in DEFAULT_THEME_MAP:
            THEME_CACHE[s] = DEFAULT_THEME_MAP[s]
            uncached.remove(s)

    # 2. เช็คจากตาราง stock_themes ใน Neon DB
    close_db_after = False
    db = db_session
    if uncached:
        if db is None:
            try:
                db = SessionLocal()
                close_db_after = True
            except Exception as e:
                print(f"Neon DB Session creation warning: {e}")
                db = None

        if db is not None:
            try:
                records = db.query(StockTheme).filter(StockTheme.symbol.in_(uncached)).all()
                for rec in records:
                    THEME_CACHE[rec.symbol] = rec.theme
                    if rec.symbol in uncached:
                        uncached.remove(rec.symbol)
            except Exception as e:
                print(f"Neon DB StockTheme query warning: {e}")

    if not uncached:
        if close_db_after and db:
            db.close()
        return {s: THEME_CACHE.get(s, DEFAULT_THEME_MAP.get(s, "General Equity")) for s in unique_syms}

    newly_classified = {}

    # 3. ลองใช้ Gemini API ก่อนถ้ามี GEMINI_API_KEY
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        try:
            client = genai.Client(api_key=gemini_key.strip())
            prompt = (
                f"Classify each stock ticker into an investment theme (e.g., Semiconductors & AI, AI Infrastructure, Cloud & Software, Photonics & Telecom, Clean Energy & Utilities, Space & Defense Tech, Healthcare, Storage & Hardware, Mobility & Tech, Fintech & Digital Assets). "
                f"Tickers: {', '.join(uncached)}. "
                "Return a raw JSON object where keys are the tickers and values are the theme strings. "
                "Do NOT include markdown backticks or explanations."
            )
            response = client.models.generate_content(
                model="gemini-3.8-flash",
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json")
            )
            parsed = json.loads(response.text.strip())
            for k, v in parsed.items():
                sym = k.strip().upper()
                theme_str = str(v).strip()
                THEME_CACHE[sym] = theme_str
                newly_classified[sym] = (theme_str, "GEMINI")
            uncached = [s for s in uncached if s not in THEME_CACHE]
        except Exception as e:
            print(f"Gemini Theme Classification Warning: {e}")

    # 4. ลองใช้ Groq ถ้ายังมีตัวที่เหลือและมี GROQ_API_KEY
    groq_key = os.getenv("GROQ_API_KEY")
    if uncached and groq_key:
        try:
            from groq import Groq
            client = Groq(api_key=groq_key.strip())
            prompt = (
                f"Analyze and categorize the following stock tickers into broad sectors: {', '.join(uncached)}. "
                "Return ONLY a valid raw JSON object where keys are the tickers and values are the themes."
            )
            response = client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.2
            )
            parsed = json.loads(response.choices[0].message.content.strip())
            for k, v in parsed.items():
                sym = k.strip().upper()
                theme_str = str(v).strip()
                THEME_CACHE[sym] = theme_str
                newly_classified[sym] = (theme_str, "GROQ")
            uncached = [s for s in uncached if s not in THEME_CACHE]
        except Exception as e:
            print(f"Groq Theme Classification Warning: {e}")

    # สำหรับตัวที่เหลือจริงๆ ให้ใช้ General Equity
    for s in uncached:
        THEME_CACHE.setdefault(s, "General Equity")
        newly_classified[s] = ("General Equity", "DEFAULT")

    # 5. บันทึกหุ้นที่จำแนกได้ใหม่ลง Neon DB ตาราง stock_themes ทันที
    if newly_classified and db is not None:
        try:
            for sym, (th, src) in newly_classified.items():
                existing = db.query(StockTheme).filter(StockTheme.symbol == sym).first()
                if existing:
                    existing.theme = th
                    existing.source = src
                    existing.updated_at = utc_now()
                else:
                    db.add(StockTheme(symbol=sym, theme=th, source=src))
            db.commit()
            try:
                print(f"[OK] Saved new stock themes {list(newly_classified.keys())} to Neon DB (stock_themes)")
            except Exception:
                pass
        except Exception as e:
            db.rollback()
            try:
                print(f"[ERROR] Failed to save StockTheme to Neon DB: {e}")
            except Exception:
                pass

    if close_db_after and db:
        db.close()

    return {s: THEME_CACHE.get(s, "General Equity") for s in unique_syms}
