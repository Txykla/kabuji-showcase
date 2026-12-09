"""Run the linked Drive check once per Bangkok day from the account service."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy.exc import SQLAlchemyError

from app.services.capital_drive import sync_drive_cash_flows
from app.services.cash_flow_csv import BANGKOK

logger = logging.getLogger(__name__)


def drive_check_time(now):
    return now.astimezone(BANGKOK).replace(hour=8, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def check_daily_capital_drive(now=None):
    now = now or datetime.now(timezone.utc)
    due = drive_check_time(now)
    if now < due:
        return {'status': 'not_due'}
    return sync_drive_cash_flows(due_since=due)


async def capital_drive_schedule_loop():
    while True:
        now = datetime.now(timezone.utc)
        due = drive_check_time(now)
        if now >= due:
            try:
                result = await asyncio.to_thread(check_daily_capital_drive, now)
                logger.info('Scheduled capital Drive check: %s', result)
            except SQLAlchemyError:
                logger.error('Scheduled capital Drive check could not access the journal database')
            due += timedelta(days=1)
        await asyncio.sleep(max(1.0, (due - datetime.now(timezone.utc)).total_seconds()))
