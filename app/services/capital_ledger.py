"""Compare manually recorded external funding to the complete broker account.

Funding uses its own historical FX, never today's FX. Current account value is
the broker snapshot's securities PLUS cash, including any AI live holdings once.
Amounts use Decimal until the JSON boundary. This is a capital comparison, not TWR.
"""
from datetime import datetime, timezone
from hashlib import sha256
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from app.database import AccountCashFlow, PositionRecord
from app.services.portfolio_fx import snapshot_fx
from app.services.portfolio_snapshots import latest_snapshot

CENT = Decimal('0.01')


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def converted(amount, source, target, rate):
    if source == target:
        return Decimal(amount)
    if source not in ('THB', 'USD') or target not in ('THB', 'USD') or not rate:
        return None
    return Decimal(amount) * rate if target == 'THB' else Decimal(amount) / rate


def money(value):
    return None if value is None else float(value.quantize(CENT, rounding=ROUND_HALF_UP))


def entry_json(row, snapshot_time):
    return {
        'id': row.id, 'kind': row.kind, 'currency': row.currency,
        'amount': money(row.amount), 'fx_rate': float(row.fx_rate) if row.fx_rate is not None else None,
        'occurred_at': utc(row.occurred_at).isoformat(), 'note': row.note,
        'created_at': utc(row.created_at).isoformat(),
        'voided_at': utc(row.voided_at).isoformat() if row.voided_at else None,
        'included_in_comparison': row.voided_at is None and utc(row.occurred_at) <= snapshot_time,
    }


def new_cash_flow(account_id, key, fields):
    return AccountCashFlow(id=str(uuid4()), account_id=account_id, idempotency_key=key,
                           kind=fields.kind, currency=fields.currency, amount=fields.amount, fx_rate=fields.fx_rate,
                           occurred_at=fields.occurred_at, note=(fields.note or '').strip() or None,
                           created_at=datetime.now(timezone.utc))


def capital_report(db, *, limit=50, offset=0):
    snapshot = latest_snapshot(db)
    if snapshot is None:
        return {'status': 'needs_snapshot', 'snapshot_id': None, 'totals': {}, 'entries': [], 'entry_count': 0}
    snapshot_time = utc(snapshot.recorded_at)
    rows = db.query(AccountCashFlow).filter(AccountCashFlow.account_id == snapshot.account_id).order_by(
        AccountCashFlow.occurred_at.desc(), AccountCashFlow.created_at.desc(), AccountCashFlow.id.desc()).all()
    active = [row for row in rows if row.voided_at is None and utc(row.occurred_at) <= snapshot_time]
    pending = [row for row in rows if row.voided_at is None and utc(row.occurred_at) > snapshot_time]
    positions = db.query(PositionRecord).filter(PositionRecord.snapshot_id == snapshot.id).all()
    reference = snapshot_fx(snapshot, positions)
    rate = Decimal(str(reference)) if reference is not None else None
    native = {currency: {'deposits': Decimal(0), 'withdrawals': Decimal(0)} for currency in ('THB', 'USD')}
    for row in active:
        native[row.currency]['deposits' if row.kind == 'deposit' else 'withdrawals'] += row.amount
    totals = {}
    for currency in ('THB', 'USD'):
        missing_fx = 0
        net = Decimal(0)
        for row in active:
            amount = converted(row.amount, row.currency, currency, row.fx_rate)
            if amount is None:
                missing_fx += 1
            else:
                net += amount if row.kind == 'deposit' else -amount
        market = converted(snapshot.total_market_value, snapshot.currency, currency, rate)
        cash = converted(snapshot.total_cash_balance, snapshot.currency, currency, rate)
        value = market + cash if market is not None and cash is not None else None
        basis = net if active and missing_fx == 0 else None
        profit = value - basis if value is not None and basis is not None else None
        totals[currency] = {
            'market_value': money(market), 'cash_balance': money(cash), 'account_value': money(value),
            'net_contributions': money(basis), 'profit_amount': money(profit),
            'net_capital_return_pct': money(profit / basis * 100) if profit is not None and basis > 0 else None,
            'missing_fx_entries': missing_fx,
        }
    return {
        'status': 'ready' if active else 'needs_history', 'snapshot_id': snapshot.id,
        'account_key': sha256(snapshot.account_id.encode()).hexdigest(),
        'snapshot_at': snapshot_time.isoformat(), 'snapshot_currency': snapshot.currency,
        'fx_rate': reference, 'basis_source': 'manual_external_cash_flows',
        'included_entries': len(active), 'pending_entries': len(pending),
        'native': {currency: {key: money(value) for key, value in amounts.items()} for currency, amounts in native.items()},
        'totals': totals, 'entries': [entry_json(row, snapshot_time) for row in rows[offset:offset + limit]],
        'entry_count': len(rows), 'limit': limit, 'offset': offset,
    }
