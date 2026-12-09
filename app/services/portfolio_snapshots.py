"""Shared selection for account views that require a known snapshot cutoff."""
from app.database import PortfolioSnapshot


def latest_snapshot(db):
    # Legacy/imported rows can have no timestamp. They cannot define the funding
    # cutoff, and PostgreSQL otherwise sorts them before known dates under DESC.
    return db.query(PortfolioSnapshot).filter(PortfolioSnapshot.recorded_at.isnot(None)).order_by(
        PortfolioSnapshot.recorded_at.desc(), PortfolioSnapshot.id.desc()
    ).first()
