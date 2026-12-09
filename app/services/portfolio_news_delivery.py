"""Authenticated News API delivery and the local retry state for the collector."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit

import httpx

from app.schemas.portfolio_news import DigestValidationError, MAX_PAYLOAD_BYTES
from app.services.portfolio_news_gemini import retry_after_seconds
from app.services.portfolio_news_local import require_news_account_workspace
from app.services.portfolio_news_lookup import NewsConfigError


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DELIVERY_MODES = ("http", "local")
LOCAL_WORKER_SUBMITTER = "worker:local"


class DeliveryError(RuntimeError):
    """A safe message that never contains the token, response body or target URL."""


class WorkerBusy(DeliveryError):
    pass


def delivery_mode(value: str) -> str:
    mode = (value or "http").strip().lower()
    if mode not in DELIVERY_MODES:
        raise NewsConfigError("PORTFOLIO_NEWS_DELIVERY must be http or local")
    return mode


def news_api_origin(value: str) -> str:
    try:
        origin = urlsplit(value)
        port = origin.port
    except ValueError:
        raise NewsConfigError("Invalid PORTFOLIO_NEWS_API_ORIGIN") from None
    if (
        not origin.hostname or origin.username is not None or origin.password is not None
        or origin.path not in ("", "/") or origin.query or origin.fragment
        or not value or any(c.isspace() or c in "\\<>\"" for c in value)
        or port == 0 or (origin.scheme != "https" and not (
            origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        raise NewsConfigError("PORTFOLIO_NEWS_API_ORIGIN must be HTTPS or loopback HTTP")
    return f"{origin.scheme}://{origin.netloc}"


def capability_token(value: str) -> str:
    if re.fullmatch(r"pn_[A-Za-z0-9_-]{20,100}", value) is None:
        raise NewsConfigError("Set a scoped PORTFOLIO_NEWS_TOKEN (pn_)")
    return value


class LocalNewsAPI:
    """In-process Portfolio News delivery calling the same service functions as /api/portfolio-news."""

    def __init__(self, *, db_engine):
        require_news_account_workspace()
        if db_engine is None:
            raise NewsConfigError("Local portfolio news delivery needs a checked worker database connection")
        self._db_engine = db_engine

    def _get_principal(self):
        from app.schemas.portfolio_news import FIXED_SOURCE
        from app.services.portfolio_news_auth import NewsPrincipal, VALID_NEWS_SCOPES

        return NewsPrincipal(
            kind="local_worker",
            submitter_identity=LOCAL_WORKER_SUBMITTER,
            source=FIXED_SOURCE,
            scopes=VALID_NEWS_SCOPES,
        )

    async def holdings(self) -> dict:
        from sqlalchemy.exc import SQLAlchemyError
        from app.portfolio_news_database import open_portfolio_news_session
        from app.services import portfolio_news_holdings as holdings_service

        try:
            with open_portfolio_news_session(db_engine=self._db_engine) as db:
                return holdings_service.get_cached_personal_holdings(db)
        except SQLAlchemyError:
            raise DeliveryError("Local portfolio news database read failed") from None

    async def digest(self, day: str) -> dict:
        from sqlalchemy.exc import SQLAlchemyError
        from app.portfolio_news_database import open_portfolio_news_session
        from app.services import portfolio_news as news_service

        try:
            with open_portfolio_news_session(db_engine=self._db_engine) as db:
                return news_service.get_digest_for_date(db, report_date_str=day)
        except SQLAlchemyError:
            raise DeliveryError("Local portfolio news database read failed") from None

    async def submit(self, payload: dict) -> dict:
        from sqlalchemy.exc import SQLAlchemyError
        from app.portfolio_news_database import open_portfolio_news_session
        from app.services import portfolio_news as news_service

        try:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise DigestValidationError("Digest payload must be valid JSON") from None
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise DeliveryError("Portfolio news digest exceeds the size limit")

        try:
            with open_portfolio_news_session(db_engine=self._db_engine) as db:
                result, _created = news_service.submit_digest(
                    db,
                    principal=self._get_principal(),
                    payload=payload,
                )
                return result
        except (news_service.DigestConflictError, news_service.HoldingsSnapshotInvalidError) as exc:
            raise DeliveryError(str(exc)) from None
        except SQLAlchemyError:
            raise DeliveryError("Local portfolio news database write failed") from None


class NewsAPI:
    def __init__(self, client: httpx.AsyncClient, origin: str, token: str, *, sleep=asyncio.sleep):
        self.client = client
        self.origin = news_api_origin(origin)
        self.headers = {"Authorization": f"Bearer {capability_token(token)}", "Accept": "application/json"}
        self.sleep = sleep

    async def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        for attempt in range(3):
            retry_after = None
            try:
                async with self.client.stream(
                    method, f"{self.origin}/api/portfolio-news/{endpoint}",
                    headers=self.headers, follow_redirects=False, **kwargs,
                ) as response:
                    if response.status_code in (200, 201):
                        mime = response.headers.get("content-type", "").split(";", 1)[0].strip()
                        if mime != "application/json":
                            raise DeliveryError("News API response was not JSON")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise DeliveryError("News API response exceeds the size limit")
                            body.extend(chunk)
                        try:
                            payload = json.loads(body)
                        except (ValueError, UnicodeError):
                            raise DeliveryError("News API response was malformed") from None
                        if not isinstance(payload, dict):
                            raise DeliveryError("News API returned an unexpected shape")
                        return payload
                    error = f"News API {method} {endpoint} returned HTTP {response.status_code}"
                    if response.status_code not in (408, 429, 500, 502, 503, 504):
                        raise DeliveryError(error)
                    retry_after = retry_after_seconds(response.headers.get("retry-after"), datetime.now(timezone.utc))
            except httpx.TransportError:
                error = f"News API {method} {endpoint} did not complete"
            if attempt == 2 or (retry_after is not None and retry_after > 30):
                raise DeliveryError(error)
            await self.sleep(max(2**attempt, retry_after or 0))
        raise AssertionError("unreachable")

    async def holdings(self) -> dict:
        return await self._request("GET", "holdings")

    async def digest(self, day: str) -> dict:
        return await self._request("GET", "digests", params={"date": day})

    async def submit(self, payload: dict) -> dict:
        return await self._request("POST", "digests", json=payload)


class NewsState:
    """Owner-private pending POST and quota backoff. The database caches finished reports."""

    def __init__(self, directory: Path):
        self.directory = directory

    @contextmanager
    def locked(self):
        # The deployed worker runs on Linux. Import lazily so validators can run on Windows.
        import fcntl

        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        details = self.directory.lstat()
        if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077:
            raise NewsConfigError("News state directory must be owned by the worker and private (0700)")
        fd = os.open(self.directory / "worker.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WorkerBusy("Another portfolio news run is already active") from None
            yield self
        finally:
            os.close(fd)

    def read(self, name: str) -> dict | None:
        path = self.directory / name
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        try:
            with os.fdopen(fd, "rb") as stream:
                details = os.fstat(stream.fileno())
                if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077:
                    raise DeliveryError("Unsafe portfolio news retry state")
                data = stream.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise DeliveryError("Portfolio news retry state exceeds the size limit")
                value = json.loads(data)
                if not isinstance(value, dict):
                    raise ValueError("Expected object")
                return value
        except (ValueError, UnicodeError, OSError):
            raise DeliveryError("Portfolio news retry state is unreadable") from None

    def write(self, name: str, payload: dict) -> None:
        fd, pending = tempfile.mkstemp(dir=self.directory, prefix=".news-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, self.directory / name)
            self._sync_directory()
        finally:
            Path(pending).unlink(missing_ok=True)

    def clear(self, name: str) -> None:
        try:
            (self.directory / name).unlink()
        except FileNotFoundError:
            return
        self._sync_directory()

    def _sync_directory(self) -> None:
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
