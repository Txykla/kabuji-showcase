"""Ephemeral browser sessions kept outside the versioned portfolio ledger schema."""
from sqlalchemy import Column, String, Text, DateTime, text
from sqlalchemy.orm import declarative_base
from app.database import engine

DashboardBase = declarative_base()

class DashboardSession(DashboardBase):
    """Revocable browser credentials; never persist the submitted master secret."""
    __tablename__ = "dashboard_sessions"
    __table_args__ = {"schema": "dashboard_auth" if engine.dialect.name == "postgresql" else None}
    read_hash = Column(String(64), primary_key=True)
    action_hash = Column(String(64), unique=True, nullable=True)
    role = Column(String(20), nullable=False)
    credential_hash = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    action_expires_at = Column(DateTime(timezone=True), nullable=True)



def initialize_dashboard_database():
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS dashboard_auth"))
    DashboardBase.metadata.create_all(bind=engine)
