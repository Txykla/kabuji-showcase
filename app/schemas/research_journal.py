import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple
from urllib.parse import urlsplit

_IDENTIFIER_RE = re.compile(r'^[A-Za-z0-9_.-]+$')
_ALLOWED_ACTIONS = frozenset({'read', 'write'})
_RUN_STATUSES = frozenset({'running', 'succeeded', 'failed', 'skipped'})
_DECISION_ACTIONS = frozenset({'BUY', 'SELL', 'HOLD', 'NO_ACTION'})
_MAX_DESCRIPTION = 4000
_MAX_TICKER_VERSION = 128
_MAX_SOURCE_URLS = 20
_MAX_SOURCE_URL_LENGTH = 2048


class JournalError(Exception):
    '''Base error for research journal operations.'''


class Validation(JournalError, ValueError):
    '''Input is invalid.'''


class Forbidden(JournalError, PermissionError):
    '''Operation is not allowed by policy.'''


class NotFound(JournalError):
    '''Requested object does not exist.'''


class Conflict(JournalError):
    '''Idempotency or uniqueness conflict.'''


def validate_identifier(value: str, name: str = 'identifier') -> str:
    '''Validate and return an unchanged 1..128 ASCII identifier.'''
    if not isinstance(value, str) or not value or len(value) > 128:
        raise Validation(f'{name} must be a non-empty ASCII string of at most 128 characters')
    if not _IDENTIFIER_RE.fullmatch(value):
        raise Validation(f'{name} may contain only ASCII letters, digits, underscores, hyphens, or dots')
    return value


def validate_page(
    limit: int,
    after_id: Optional[str] = None,
) -> Tuple[int, Optional[str]]:
    '''Validate pagination bounds and optional cursor.'''
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise Validation('limit must be an integer between 1 and 100')
    if after_id is not None:
        after_id = validate_identifier(after_id, 'after_id')
    return limit, after_id


@dataclass(frozen=True)
class Policy:
    '''Scoped paper-mode read/write policy.'''

    paper: bool
    read_portfolios: frozenset
    write_portfolios: frozenset

    def __post_init__(self) -> None:
        if self.paper is not True:
            raise Validation('only paper mode is supported')
        if (
            type(self.read_portfolios) is not frozenset
            or type(self.write_portfolios) is not frozenset
        ):
            raise Validation('read_portfolios and write_portfolios must be frozensets')
        for portfolios in (self.read_portfolios, self.write_portfolios):
            for portfolio in portfolios:
                validate_identifier(portfolio, 'portfolio')

    def require(self, portfolio: str, action: str) -> None:
        '''Allow only named paper read/write permissions for an explicit portfolio.'''
        portfolio = validate_identifier(portfolio, 'portfolio')
        if not isinstance(action, str) or action not in _ALLOWED_ACTIONS:
            raise Forbidden(f'action {action!r} is not allowed')
        allowed = self.read_portfolios if action == 'read' else self.write_portfolios
        if portfolio not in allowed:
            raise Forbidden(f'portfolio {portfolio!r} is not allowed for {action}')


def _reject_unknown(document: dict, allowed: frozenset) -> None:
    for key in document:
        if not isinstance(key, str):
            raise Validation('field names must be strings')
    unknown = sorted(set(document) - set(allowed))
    if unknown:
        raise Validation('unknown field(s): ' + ', '.join(unknown))


def _required_identifier(document: dict, key: str) -> str:
    if key not in document:
        raise Validation(f'{key} is required')
    return validate_identifier(document[key], key)


def _optional_identifier(document: dict, key: str) -> Optional[str]:
    if key not in document or document[key] is None:
        return None
    return validate_identifier(document[key], key)


def _optional_description(document: dict, key: str) -> Optional[str]:
    if key not in document or document[key] is None:
        return None
    value = document[key]
    if not isinstance(value, str):
        raise Validation(f'{key} must be a string or null')
    if len(value) > _MAX_DESCRIPTION:
        raise Validation(f'{key} must be at most {_MAX_DESCRIPTION} characters')
    return value


def _optional_short(document: dict, key: str) -> Optional[str]:
    if key not in document or document[key] is None:
        return None
    value = document[key]
    if not isinstance(value, str) or not value:
        raise Validation(f'{key} must be a non-empty string or null')
    if len(value) > _MAX_TICKER_VERSION:
        raise Validation(f'{key} must be at most {_MAX_TICKER_VERSION} characters')
    return value


def _parse_timestamp(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise Validation(f'{name} must be an ISO-8601 timestamp string or null')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise Validation(f'{name} must be a valid ISO-8601 timestamp') from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Validation(f'{name} must include a timezone offset')
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        raise Validation(f'{name} is outside the representable UTC range') from None


def _optional_timestamp(document: dict, key: str) -> Optional[datetime]:
    if key not in document or document[key] is None:
        return None
    return _parse_timestamp(document[key], key)


def _format_timestamp(value: datetime) -> str:
    return value.isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _format_optional_timestamp(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else _format_timestamp(value)


def _normalize_source_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise Validation('source_urls must contain only non-empty strings')
    if len(value) > _MAX_SOURCE_URL_LENGTH:
        raise Validation(f'source URL must be at most {_MAX_SOURCE_URL_LENGTH} characters')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise Validation('source URL must not contain ASCII control characters')
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise Validation('source URL must be a valid absolute URL') from None
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise Validation('source URL must be absolute http/https with a hostname')
    if parsed.username is not None or parsed.password is not None:
        raise Validation('source URL must not include credentials')
    if any(ch.isspace() for ch in parsed.hostname):
        raise Validation('source URL hostname must not contain whitespace')
    return value


def _normalize_source_urls(document: dict) -> list:
    if 'source_urls' not in document:
        raise Validation('source_urls is required')
    raw = document['source_urls']
    if not isinstance(raw, list):
        raise Validation('source_urls must be a list')
    if len(raw) > _MAX_SOURCE_URLS:
        raise Validation(f'source_urls must contain at most {_MAX_SOURCE_URLS} URLs')
    return [_normalize_source_url(item) for item in raw]


def validate_run(document: object) -> dict:
    if not isinstance(document, dict):
        raise Validation('run document must be an object')
    allowed = frozenset({
        'run_id', 'idempotency_key', 'portfolio', 'status', 'strategy_version',
        'rule_version', 'scheduled_at', 'started_at', 'finished_at',
        'summary', 'error_summary',
    })
    _reject_unknown(document, allowed)
    run_id = _required_identifier(document, 'run_id')
    idempotency_key = _required_identifier(document, 'idempotency_key')
    portfolio = _required_identifier(document, 'portfolio')
    if 'status' not in document or not isinstance(document['status'], str) or document['status'] not in _RUN_STATUSES:
        raise Validation('status must be one of running, succeeded, failed, skipped')
    status = document['status']
    strategy_version = _optional_short(document, 'strategy_version')
    rule_version = _optional_short(document, 'rule_version')
    scheduled_at = _optional_timestamp(document, 'scheduled_at')
    started_at = _optional_timestamp(document, 'started_at')
    finished_at = _optional_timestamp(document, 'finished_at')
    if started_at is not None and finished_at is not None and finished_at < started_at:
        raise Validation('finished_at must not be before started_at')
    summary = _optional_description(document, 'summary')
    error_summary = _optional_description(document, 'error_summary')
    return {
        'run_id': run_id,
        'idempotency_key': idempotency_key,
        'portfolio': portfolio,
        'status': status,
        'strategy_version': strategy_version,
        'rule_version': rule_version,
        'scheduled_at': _format_optional_timestamp(scheduled_at),
        'started_at': _format_optional_timestamp(started_at),
        'finished_at': _format_optional_timestamp(finished_at),
        'summary': summary,
        'error_summary': error_summary,
    }


def validate_decision(document: object, allow_order_ref: bool = False) -> dict:
    if not isinstance(document, dict):
        raise Validation('decision document must be an object')
    allowed = frozenset({
        'decision_id', 'idempotency_key', 'run_id', 'portfolio', 'action',
        'ticker', 'thesis', 'rule_version', 'source_ts', 'market_ts',
        'observed_ts', 'source_urls', 'order_ref',
    })
    _reject_unknown(document, allowed)
    decision_id = _required_identifier(document, 'decision_id')
    idempotency_key = _required_identifier(document, 'idempotency_key')
    run_id = _required_identifier(document, 'run_id')
    portfolio = _required_identifier(document, 'portfolio')
    if 'action' not in document or not isinstance(document['action'], str) or document['action'] not in _DECISION_ACTIONS:
        raise Validation('action must be one of BUY, SELL, HOLD, NO_ACTION')
    action = document['action']
    ticker = _optional_short(document, 'ticker')
    thesis = _optional_description(document, 'thesis')
    rule_version = _optional_short(document, 'rule_version')
    source_ts = _optional_timestamp(document, 'source_ts')
    market_ts = _optional_timestamp(document, 'market_ts')
    observed_ts = _optional_timestamp(document, 'observed_ts')
    source_urls = _normalize_source_urls(document)
    order_ref = None
    if 'order_ref' in document and document['order_ref'] is not None:
        if not allow_order_ref:
            raise Validation('order_ref must be null')
        order_ref = _optional_identifier(document, 'order_ref')
    return {
        'decision_id': decision_id,
        'idempotency_key': idempotency_key,
        'run_id': run_id,
        'portfolio': portfolio,
        'action': action,
        'ticker': ticker,
        'thesis': thesis,
        'rule_version': rule_version,
        'source_ts': _format_optional_timestamp(source_ts),
        'market_ts': _format_optional_timestamp(market_ts),
        'observed_ts': _format_optional_timestamp(observed_ts),
        'source_urls': source_urls,
        'order_ref': order_ref,
    }
