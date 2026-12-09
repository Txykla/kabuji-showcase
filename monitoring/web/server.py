#!/usr/bin/env python3
"""AI-Bridge v1.2 web console & PIN-gated control surface (Python 3 stdlib only).

Renders a CRM-style Thai admin console directly from the live state files under
~/projects/ai-bridge on every GET request, and exposes a PIN-gated
``POST /api/activate`` endpoint that flips a ``draft`` spec in ``inbox/`` to
``status: active``.
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

WEB_DIR = Path(__file__).resolve().parent
ROOT_DIR = WEB_DIR.parent
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from set_pin import verify_pin  # noqa: E402
from ui import (  # noqa: E402
    render_jobs_page,
    render_quota_view,
    render_vps_view,
    render_webool_view,
)

BANGKOK_TZ = timezone(timedelta(hours=7))
BIND_HOST = os.environ.get("AI_BRIDGE_WEB_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("AI_BRIDGE_WEB_PORT", "8787"))

HEADER_LINE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60.0


def now_bangkok_str() -> str:
    return datetime.now(BANGKOK_TZ).strftime("%Y-%m-%d %H:%M:%S +07:00")


def now_bangkok_iso() -> str:
    return datetime.now(BANGKOK_TZ).isoformat(timespec="seconds")


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def safe_read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def safe_read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except json.JSONDecodeError:
                continue
    except Exception:
        return []
    return rows


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_coordinator_once(root_dir: Path, timeout_seconds: float = 10.0) -> tuple[bool, str | None]:
    """Synchronously run one ``coordinator.py --once`` pass after activation.

    Appends subprocess output to ``<root_dir>/state/cron.log``. Concurrency
    with the 5-minute cron is guarded by ``state/coordinator.lock`` (``fcntl.flock``)
    inside ``coordinator.py`` and backed by the SHA-256 ledger.

    Returns ``(True, None)`` on exit 0, or ``(False, note)`` on timeout/error.
    """
    cron_log = root_dir / "state" / "cron.log"
    cron_log.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["/usr/bin/python3", str(ROOT_DIR / "coordinator.py"), "--once"]
    if root_dir.resolve() != ROOT_DIR.resolve():
        cmd.extend(["--root", str(root_dir.resolve())])

    try:
        with cron_log.open("a", encoding="utf-8") as log_fh:
            proc = subprocess.run(
                cmd,
                cwd=str(ROOT_DIR),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                timeout=timeout_seconds,
                check=False,
            )
        if proc.returncode != 0:
            note = f"coordinator exited with code {proc.returncode}; cron backstop will retry"
            with cron_log.open("a", encoding="utf-8") as log_fh:
                log_fh.write(f"[{now_bangkok_iso()}] instant dispatch error: {note}\n")
            return False, note
        return True, None
    except subprocess.TimeoutExpired:
        note = f"coordinator timed out after {int(timeout_seconds)}s; cron backstop will retry"
        with cron_log.open("a", encoding="utf-8") as log_fh:
            log_fh.write(f"[{now_bangkok_iso()}] instant dispatch timeout: {note}\n")
        return False, note
    except Exception as exc:  # noqa: BLE001
        note = f"coordinator invocation failed ({exc}); cron backstop will retry"
        with cron_log.open("a", encoding="utf-8") as log_fh:
            log_fh.write(f"[{now_bangkok_iso()}] instant dispatch exception: {note}\n")
        return False, note


def parse_header(text: str) -> dict[str, str]:
    """Parse ``key: value`` header lines at the top of a Markdown spec."""
    cleaned = text.lstrip("\ufeff")
    lines = cleaned.splitlines()
    if not lines:
        return {}

    header: dict[str, str] = {}
    start_idx = 0
    in_frontmatter = False

    if lines[0].strip() == "---":
        in_frontmatter = True
        start_idx = 1

    for line in lines[start_idx:]:
        stripped = line.strip()
        if in_frontmatter and stripped == "---":
            break
        if not stripped:
            if not in_frontmatter:
                break
            continue
        match = HEADER_LINE_RE.match(line)
        if not match:
            if not in_frontmatter:
                break
            continue
        key = match.group(1).strip().lower()
        val = match.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        header[key] = val

    return header


def rewrite_spec_status_active(spec_path: Path) -> tuple[str, str]:
    """Atomically rewrite a draft spec's ``status:`` header line to ``status: active``.

    Returns ``(title, session)``. Raises ``ValueError`` if the spec is not a draft.
    """
    raw_text = spec_path.read_text(encoding="utf-8")
    has_bom = raw_text.startswith("\ufeff")
    body = raw_text[1:] if has_bom else raw_text
    header = parse_header(body)

    if header.get("status", "").lower() != "draft":
        raise ValueError("Spec is not in draft status")

    lines = body.splitlines(keepends=True)
    in_frontmatter = bool(lines and lines[0].strip() == "---")
    start_idx = 1 if in_frontmatter else 0
    replaced = False

    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        stripped = line.strip()
        if in_frontmatter and stripped == "---":
            break
        if not stripped and not in_frontmatter:
            break
        match = HEADER_LINE_RE.match(line.rstrip("\r\n"))
        if not match:
            if not in_frontmatter:
                break
            continue
        if match.group(1).strip().lower() == "status":
            newline = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            lines[idx] = f"status: active{newline}"
            replaced = True
            break

    if not replaced:
        raise ValueError("Could not locate status header line")

    new_text = ("\ufeff" if has_bom else "") + "".join(lines)
    tmp_path = spec_path.parent / f".{spec_path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path.write_text(new_text, encoding="utf-8")
    os.replace(tmp_path, spec_path)

    title = header.get("title") or spec_path.name
    session = header.get("session") or "agy"
    return title, session


class PinRateLimiter:
    """In-memory per-source lockout: 5 failures -> 60-second lock."""

    def __init__(self, max_attempts: int = MAX_FAILED_ATTEMPTS, lock_seconds: float = LOCKOUT_SECONDS) -> None:
        self._max_attempts = max_attempts
        self._lock_seconds = lock_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}

    def is_locked(self, source: str) -> float:
        """Return remaining lock seconds (> 0 if locked, 0.0 if allowed)."""
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(source, 0.0)
            if now < until:
                return until - now
            if until > 0.0:
                self._locked_until.pop(source, None)
                self._failures.pop(source, None)
            return 0.0

    def record_failure(self, source: str) -> bool:
        """Record a failed PIN attempt. Returns True if source is now locked."""
        now = time.monotonic()
        with self._lock:
            count = self._failures.get(source, 0) + 1
            if count >= self._max_attempts:
                self._failures[source] = count
                self._locked_until[source] = now + self._lock_seconds
                return True
            self._failures[source] = count
            return False

    def record_success(self, source: str) -> None:
        with self._lock:
            self._failures.pop(source, None)
            self._locked_until.pop(source, None)


def load_dashboard_data(root: Path) -> dict[str, Any]:
    # 1. work/*/job.json
    jobs_by_id: dict[str, dict[str, Any]] = {}
    work_dir = root / "work"
    if work_dir.is_dir():
        for job_dir in sorted(work_dir.iterdir()):
            if not job_dir.is_dir():
                continue
            job_id = job_dir.name
            meta = safe_read_json(job_dir / "job.json")
            if isinstance(meta, dict):
                jobs_by_id[job_id] = meta
            else:
                jobs_by_id[job_id] = {"job_id": job_id, "title": job_id, "session": "agy"}

    # 2. state/results.jsonl (latest result per job_id wins)
    results_by_id: dict[str, dict[str, Any]] = {}
    for rec in safe_read_jsonl(root / "state" / "results.jsonl"):
        jid = rec.get("job_id")
        if jid:
            results_by_id[str(jid)] = rec

    # 3. queue/*.jsonl (grouped by session)
    queued_by_session: dict[str, list[dict[str, Any]]] = {}
    queued_job_ids: set[str] = set()
    queue_entries_by_id: dict[str, dict[str, Any]] = {}
    total_queued_now = 0
    queue_dir = root / "queue"
    if queue_dir.is_dir():
        for qfile in sorted(queue_dir.glob("*.jsonl")):
            session_name = qfile.stem
            items = safe_read_jsonl(qfile)
            if not items:
                continue
            enriched: list[dict[str, Any]] = []
            for item in items:
                job_id = str(item.get("job_id", ""))
                meta = jobs_by_id.get(job_id, {})
                entry = {
                    "job_id": job_id,
                    "title": item.get("title") or meta.get("title") or job_id or "-",
                    "session": meta.get("session") or session_name,
                    "queued_at": item.get("queued_at") or meta.get("queued_at") or "-",
                    "source_file": meta.get("source_file") or "-",
                }
                if job_id:
                    queued_job_ids.add(job_id)
                    queue_entries_by_id[job_id] = entry
                if job_id not in results_by_id:
                    enriched.append(entry)
            if enriched:
                queued_by_session[session_name] = enriched
                total_queued_now += len(enriched)

    # 4. inbox/*.md -> draft & pending-active (queued) specs
    draft_cards: list[dict[str, Any]] = []
    inbox_active_cards: list[dict[str, Any]] = []
    inbox_dir = root / "inbox"
    if inbox_dir.is_dir():
        for spec_path in sorted(inbox_dir.glob("*.md")):
            if not spec_path.is_file():
                continue
            try:
                text = spec_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            header = parse_header(text)
            status_val = header.get("status", "").lower()
            title = header.get("title") or spec_path.name
            session = header.get("session") or "agy"
            mtime = datetime.fromtimestamp(spec_path.stat().st_mtime, tz=BANGKOK_TZ).isoformat(
                timespec="seconds"
            )
            card = {
                "filename": spec_path.name,
                "title": title,
                "session": session,
                "timestamp": mtime,
                "source_file": spec_path.name,
            }
            if status_val == "draft":
                card["status"] = "draft"
                draft_cards.append(card)
            elif status_val == "active":
                card["status"] = "queued"
                card["note"] = "รอ coordinator นำเข้าคิว"
                inbox_active_cards.append(card)

    # 5. outbox/notify.jsonl (newest last in file)
    notify_events = safe_read_jsonl(root / "outbox" / "notify.jsonl")
    latest_notify_by_file: dict[str, dict[str, Any]] = {}
    for ev in notify_events:
        sf = ev.get("source_file")
        if sf:
            latest_notify_by_file[str(sf)] = ev

    # 6. state/ledger.json
    ledger_raw = safe_read_json(root / "state" / "ledger.json")
    ledger: dict[str, dict[str, Any]] = ledger_raw if isinstance(ledger_raw, dict) else {}

    ledger_rows: list[dict[str, Any]] = []
    queued_state_count = 0
    rejected_state_count = 0

    for filename, entry in ledger.items():
        if not isinstance(entry, dict):
            continue
        state = str(entry.get("state") or "unknown")
        job_id = entry.get("job_id")
        result_rec = results_by_id.get(str(job_id)) if job_id else None
        display_state = str(result_rec.get("status")) if result_rec else state

        if state == "queued":
            queued_state_count += 1
        elif state == "rejected":
            rejected_state_count += 1

        meta = jobs_by_id.get(str(job_id), {}) if job_id else {}
        ev_meta = latest_notify_by_file.get(str(filename), {})

        title = meta.get("title") or ev_meta.get("title") or filename
        session = meta.get("session") or ev_meta.get("session") or "-"
        ts = (
            (result_rec.get("finished_at") if result_rec else None)
            or entry.get("queued_at")
            or entry.get("rejected_at")
            or ev_meta.get("timestamp")
            or ""
        )
        reason = (result_rec.get("summary") if result_rec else None) or entry.get("reason") or ""

        ledger_rows.append(
            {
                "filename": str(filename),
                "job_id": str(job_id) if job_id else "",
                "title": str(title),
                "session": str(session),
                "state": display_state,
                "reason": str(reason),
                "timestamp": str(ts),
            }
        )

    ledger_rows.sort(key=lambda r: r["timestamp"], reverse=True)

    # 7. Build 6-status card groups: draft, queued, working, done, rejected, failed
    queued_cards: list[dict[str, Any]] = list(inbox_active_cards)
    working_cards: list[dict[str, Any]] = []
    done_cards: list[dict[str, Any]] = []
    failed_cards: list[dict[str, Any]] = []
    rejected_cards: list[dict[str, Any]] = []

    all_job_ids = sorted(set(jobs_by_id.keys()) | set(results_by_id.keys()) | queued_job_ids)
    for job_id in all_job_ids:
        meta = jobs_by_id.get(job_id, {})
        qmeta = queue_entries_by_id.get(job_id, {})
        res = results_by_id.get(job_id)

        title = str(
            (res.get("title") if res else None)
            or meta.get("title")
            or qmeta.get("title")
            or job_id
        )
        session = str(
            (res.get("session") if res else None)
            or meta.get("session")
            or qmeta.get("session")
            or "agy"
        )
        source_file = str(
            (res.get("source_file") if res else None)
            or meta.get("source_file")
            or qmeta.get("source_file")
            or "-"
        )

        if res and res.get("status") == "done":
            done_cards.append(
                {
                    "job_id": job_id,
                    "title": title,
                    "session": session,
                    "source_file": source_file,
                    "status": "done",
                    "summary": str(res.get("summary") or ""),
                    "timestamp": str(res.get("finished_at") or ""),
                }
            )
        elif res and res.get("status") == "failed":
            failed_cards.append(
                {
                    "job_id": job_id,
                    "title": title,
                    "session": session,
                    "source_file": source_file,
                    "status": "failed",
                    "summary": str(res.get("summary") or ""),
                    "timestamp": str(res.get("finished_at") or ""),
                }
            )
        else:
            job_dir = work_dir / job_id
            has_working_marker = (job_dir / "working").exists()
            if job_dir.is_dir() and (job_id not in queued_job_ids or has_working_marker):
                working_cards.append(
                    {
                        "job_id": job_id,
                        "title": title,
                        "session": session,
                        "source_file": source_file,
                        "status": "working",
                        "timestamp": str(meta.get("queued_at") or ""),
                    }
                )
            elif job_id in queued_job_ids:
                queued_cards.append(
                    {
                        "job_id": job_id,
                        "title": title,
                        "session": session,
                        "source_file": source_file,
                        "status": "queued",
                        "timestamp": str(qmeta.get("queued_at") or meta.get("queued_at") or ""),
                    }
                )

    # Rejected files in rejected/
    rejected_files = (
        sorted(p.name for p in (root / "rejected").iterdir() if p.is_file())
        if (root / "rejected").is_dir()
        else []
    )
    for fname in rejected_files:
        lentry = ledger.get(fname, {}) if isinstance(ledger.get(fname), dict) else {}
        ev = latest_notify_by_file.get(fname, {})
        rejected_cards.append(
            {
                "filename": fname,
                "title": str(ev.get("title") or fname),
                "session": str(ev.get("session") or "-"),
                "source_file": fname,
                "status": "rejected",
                "summary": str(lentry.get("reason") or ev.get("reason") or "screening_failed"),
                "timestamp": str(lentry.get("rejected_at") or ev.get("timestamp") or ""),
            }
        )

    done_cards.sort(key=lambda c: c["timestamp"], reverse=True)
    failed_cards.sort(key=lambda c: c["timestamp"], reverse=True)
    rejected_cards.sort(key=lambda c: c["timestamp"], reverse=True)
    queued_cards.sort(key=lambda c: c["timestamp"], reverse=True)
    working_cards.sort(key=lambda c: c["timestamp"], reverse=True)

    done_files = (
        sorted(p.name for p in (root / "done").iterdir() if p.is_file())
        if (root / "done").is_dir()
        else []
    )

    latest_events = list(reversed(notify_events[-20:]))
    pin_configured = (root / "state" / "pin.hash").is_file()

    return {
        "updated_at": now_bangkok_str(),
        "pin_configured": pin_configured,
        "stats": {
            "draft": len(draft_cards),
            "queued_now": total_queued_now + len(inbox_active_cards),
            "working": len(working_cards),
            "done": len(done_cards),
            "failed": len(failed_cards),
            "rejected": len(rejected_cards),
            "total_ledger": len(ledger_rows),
            "queued_state": queued_state_count,
            "rejected_state": rejected_state_count,
        },
        "groups": {
            "draft": draft_cards,
            "queued": queued_cards,
            "working": working_cards,
            "done": done_cards,
            "rejected": rejected_cards,
            "failed": failed_cards,
        },
        "queued_by_session": queued_by_session,
        "ledger_rows": ledger_rows,
        "latest_events": latest_events,
        "done_count": len(done_files),
        "rejected_dir_count": len(rejected_files),
    }


def render_html(data: dict[str, Any]) -> str:
    return render_jobs_page(data)


MONITOR_STALE_SECONDS = 15 * 60


def load_monitor_section(root: Path, section_key: str) -> tuple[dict[str, Any] | None, str, bool, str]:
    """Load one monitor section from ``state/monitors.json`` only (never blocks on network).

    Returns ``(section_dict_or_none, updated_at_str, is_stale, stale_reason)``.
    """
    snap_path = root / "state" / "monitors.json"
    if not snap_path.is_file():
        return None, "ไม่มีข้อมูล", True, "ยังไม่มีไฟล์ state/monitors.json (รอ collector รอบถัดไป)"

    snap = safe_read_json(snap_path)
    if not isinstance(snap, dict):
        return None, "ไม่มีข้อมูล", True, "ไม่สามารถอ่านไฟล์ state/monitors.json ได้"

    sec = snap.get(section_key)
    if not isinstance(sec, dict):
        return None, "ไม่มีข้อมูล", True, f"ไม่พบส่วนข้อมูล {section_key} ใน snapshot"

    updated_at = str(sec.get("updated_at") or snap.get("generated_at") or "")
    if not updated_at:
        return sec, "ไม่ทราบเวลา", True, "ไม่พบเวลาอัปเดต (updated_at) ใน snapshot"

    try:
        dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BANGKOK_TZ)
        age_sec = (datetime.now(BANGKOK_TZ) - dt.astimezone(BANGKOK_TZ)).total_seconds()
        if age_sec > MONITOR_STALE_SECONDS:
            age_min = int(age_sec // 60)
            return (
                sec,
                updated_at,
                True,
                f"ข้อมูลเก่ากว่า 15 นาที (อัปเดตล่าสุดเมื่อ {age_min} นาทีที่แล้ว — ไม่แสดงค่าเก่าเป็นข้อมูลสด)",
            )
    except ValueError:
        return sec, updated_at, True, "รูปแบบเวลา updated_at ไม่ถูกต้อง"

    return sec, updated_at, False, ""


def render_quota_page(root: Path) -> str:
    return render_quota_view(*load_monitor_section(root, "quota"))


def render_vps_page(root: Path) -> str:
    return render_vps_view(*load_monitor_section(root, "vps"))


def render_webool_page(root: Path) -> str:
    return render_webool_view(*load_monitor_section(root, "webool"))


class BridgeConsoleServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address: tuple[str, int],
        root_dir: Path = ROOT_DIR,
        quiet: bool = False,
    ) -> None:
        self.root_dir = root_dir
        self.pin_limiter = PinRateLimiter()
        self.quiet = quiet
        super().__init__(server_address, BridgeConsoleHandler)


class BridgeConsoleHandler(BaseHTTPRequestHandler):
    server: BridgeConsoleServer

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _client_source(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "").strip()
        if forwarded:
            return forwarded.split(",", 1)[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            html_out = render_html(load_dashboard_data(self.server.root_dir))
        elif path == "/quota":
            html_out = render_quota_page(self.server.root_dir)
        elif path == "/vps":
            html_out = render_vps_page(self.server.root_dir)
        elif path == "/webool":
            html_out = render_webool_page(self.server.root_dir)
        else:
            self.send_response(HTTPStatus.NOT_FOUND)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Not Found\n")
            return

        body = html_out.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path != "/api/activate":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return

        source = self._client_source()
        remaining = self.server.pin_limiter.is_locked(source)
        if remaining > 0:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": "Too many failed attempts. Try again later."},
            )
            return

        pin_path = self.server.root_dir / "state" / "pin.hash"
        if not pin_path.is_file():
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "PIN is not configured"},
            )
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid request"})
            return
        if length <= 0 or length > 8192:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid request"})
            return

        raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
        ctype = self.headers.get("Content-Type", "").lower()
        filename = ""
        pin = ""
        if "application/json" in ctype:
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid request"})
                return
            if isinstance(parsed, dict):
                filename = str(parsed.get("file") or "")
                pin = str(parsed.get("pin") or "")
        else:
            form = urllib.parse.parse_qs(raw_body, keep_blank_values=False)
            filename = (form.get("file") or [""])[0]
            pin = (form.get("pin") or [""])[0]

        stored_hash = pin_path.read_text(encoding="utf-8", errors="replace").strip()
        if not pin or not verify_pin(pin, stored_hash):
            locked = self.server.pin_limiter.record_failure(source)
            if locked:
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"ok": False, "error": "Too many failed attempts. Try again later."},
                )
            else:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid PIN"})
            return

        self.server.pin_limiter.record_success(source)

        # Validate filename strictly (no path traversal)
        if (
            not filename
            or not filename.endswith(".md")
            or Path(filename).name != filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
        ):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid spec file"})
            return

        spec_path = self.server.root_dir / "inbox" / filename
        if not spec_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Spec file not found"})
            return

        try:
            title, session = rewrite_spec_status_active(spec_path)
        except ValueError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
            return
        except Exception:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": "Failed to activate spec"},
            )
            return

        append_jsonl(
            self.server.root_dir / "outbox" / "notify.jsonl",
            {
                "event": "activated",
                "source_file": filename,
                "session": session,
                "title": title,
                "timestamp": now_bangkok_iso(),
            },
        )
        dispatched, dispatch_note = run_coordinator_once(self.server.root_dir)
        payload: dict[str, Any] = {
            "ok": True,
            "file": filename,
            "status": "active",
            "dispatch": "ok" if dispatched else "deferred",
        }
        if dispatch_note:
            payload["dispatch_note"] = dispatch_note
        self._send_json(HTTPStatus.OK, payload)

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.quiet:
            return
        sys.stderr.write(f"[{now_bangkok_str()}] {self.address_string()} - {format % args}\n")
        sys.stderr.flush()


def main() -> int:
    server = BridgeConsoleServer((BIND_HOST, BIND_PORT), root_dir=ROOT_DIR)
    sys.stderr.write(
        f"[{now_bangkok_str()}] AI-Bridge Console listening on http://{BIND_HOST}:{BIND_PORT}\n"
    )
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
