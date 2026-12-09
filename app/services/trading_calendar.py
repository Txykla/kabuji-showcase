"""Trading Calendar and Market Schedule Service for Personal Alpha.

Calculates US market sessions (ET), NYSE holiday closures, and run execution schedule alignment.
"""

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
UTC = timezone.utc


def _calculate_easter(year: int) -> date:
    """Calculate Western Easter Sunday using the anonymous Gregorian algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_date(d: date) -> date:
    """Shift weekend holiday to observed weekday (Saturday -> Friday, Sunday -> Monday)."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def _nth_weekday_of_month(year: int, month: int, target_weekday: int, n: int) -> date:
    """Find the n-th target weekday (0=Mon, 6=Sun) of a month."""
    first = date(year, month, 1)
    offset = (target_weekday - first.weekday()) % 7
    first_target = first + timedelta(days=offset)
    return first_target + timedelta(weeks=n - 1)


def _last_weekday_of_month(year: int, month: int, target_weekday: int) -> date:
    """Find the last target weekday of a month."""
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day = next_month_first - timedelta(days=1)
    offset = (last_day.weekday() - target_weekday) % 7
    return last_day - timedelta(days=offset)


def get_nyse_holidays(year: int) -> Dict[date, str]:
    """Return dictionary of observed NYSE market holidays for a given year."""
    holidays = {}

    # New Year's Day (Jan 1)
    ny_day = _observed_date(date(year, 1, 1))
    if ny_day.year == year:
        holidays[ny_day] = "New Year's Day"

    # Martin Luther King Jr. Day (Third Monday of January)
    holidays[_nth_weekday_of_month(year, 1, 0, 3)] = "Martin Luther King Jr. Day"

    # Washington's Birthday / Presidents Day (Third Monday of February)
    holidays[_nth_weekday_of_month(year, 2, 0, 3)] = "Washington's Birthday"

    # Good Friday (Friday before Easter)
    easter = _calculate_easter(year)
    good_friday = easter - timedelta(days=2)
    holidays[good_friday] = "Good Friday"

    # Memorial Day (Last Monday of May)
    holidays[_last_weekday_of_month(year, 5, 0)] = "Memorial Day"

    # Juneteenth National Independence Day (June 19, observed)
    if year >= 2021:
        holidays[_observed_date(date(year, 6, 19))] = "Juneteenth National Independence Day"

    # Independence Day (July 4, observed)
    holidays[_observed_date(date(year, 7, 4))] = "Independence Day"

    # Labor Day (First Monday of September)
    holidays[_nth_weekday_of_month(year, 9, 0, 1)] = "Labor Day"

    # Thanksgiving Day (Fourth Thursday of November)
    holidays[_nth_weekday_of_month(year, 11, 3, 4)] = "Thanksgiving Day"

    # Christmas Day (December 25, observed)
    holidays[_observed_date(date(year, 12, 25))] = "Christmas Day"

    return holidays


def is_nyse_holiday(d: date) -> Tuple[bool, Optional[str]]:
    """Check if a date is an observed NYSE holiday."""
    holidays = get_nyse_holidays(d.year)
    if d in holidays:
        return True, holidays[d]
    return False, None


def get_market_session(dt: Optional[datetime] = None) -> Dict[str, Any]:
    """Determine current US Market session and calendar state.

    Input dt should be timezone-aware UTC or default to now UTC.
    """
    if dt is None:
        dt = datetime.now(UTC)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)

    ny_time = dt.astimezone(NY_TZ)
    ny_date = ny_time.date()
    weekday = ny_time.weekday()  # 0=Monday, 6=Sunday

    is_weekend = weekday >= 5
    is_holiday, holiday_name = is_nyse_holiday(ny_date)

    minutes = ny_time.hour * 60 + ny_time.minute
    pre_start = 4 * 60        # 04:00 ET
    reg_start = 9 * 60 + 30   # 09:30 ET
    reg_end = 16 * 60         # 16:00 ET
    post_end = 20 * 60        # 20:00 ET

    if is_weekend or is_holiday:
        session = "CLOSED"
        is_open = False
        is_regular = False
    elif pre_start <= minutes < reg_start:
        session = "PRE_MARKET"
        is_open = True
        is_regular = False
    elif reg_start <= minutes < reg_end:
        session = "REGULAR"
        is_open = True
        is_regular = True
    elif reg_end <= minutes < post_end:
        session = "POST_MARKET"
        is_open = True
        is_regular = False
    else:
        session = "CLOSED"
        is_open = False
        is_regular = False

    return {
        "session": session,
        "is_open": is_open,
        "is_regular_open": is_regular,
        "is_weekend": is_weekend,
        "is_holiday": is_holiday,
        "holiday_name": holiday_name,
        "utc_timestamp": dt.isoformat(),
        "ny_timestamp": ny_time.isoformat(),
        "ny_date": ny_date.isoformat(),
        "ny_time": ny_time.strftime("%H:%M:%S"),
    }


def classify_run_schedule(
    scheduled_at: Optional[datetime],
    started_at: Optional[datetime],
    tolerance_seconds: int = 300,
) -> Dict[str, Any]:
    """Classify run execution timing relative to its schedule.

    Status:
    - UNSCHEDULED: scheduled_at is None
    - MISSED: scheduled_at is in the past and started_at is None
    - ON_TIME: abs(started_at - scheduled_at) <= tolerance_seconds
    - EARLY: started_at < scheduled_at - tolerance_seconds
    - LATE: started_at > scheduled_at + tolerance_seconds
    """
    if scheduled_at is None:
        session_info = get_market_session(started_at) if started_at else get_market_session()
        return {
            "schedule_status": "UNSCHEDULED",
            "delay_seconds": None,
            "session": session_info["session"],
            "on_time": True,
        }

    # Normalize to UTC
    if scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=UTC)
    else:
        scheduled_at = scheduled_at.astimezone(UTC)

    session_info = get_market_session(scheduled_at)

    if started_at is None:
        now = datetime.now(UTC)
        is_missed = (now - scheduled_at).total_seconds() > tolerance_seconds
        return {
            "schedule_status": "MISSED" if is_missed else "PENDING",
            "delay_seconds": None,
            "session": session_info["session"],
            "on_time": False if is_missed else None,
        }

    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    else:
        started_at = started_at.astimezone(UTC)

    diff = (started_at - scheduled_at).total_seconds()

    if abs(diff) <= tolerance_seconds:
        status = "ON_TIME"
        on_time = True
    elif diff > tolerance_seconds:
        status = "LATE"
        on_time = False
    else:
        status = "EARLY"
        on_time = False

    return {
        "schedule_status": status,
        "delay_seconds": round(diff, 3),
        "session": session_info["session"],
        "on_time": on_time,
    }
