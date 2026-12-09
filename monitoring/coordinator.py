#!/usr/bin/env python3
"""AI-Bridge v1 file-based task coordinator.

Polls ``inbox/*.md`` for specs with ``status: active``, screens them for
secrets and destructive commands, and queues clean specs into ``work/`` and
``queue/<session>.jsonl``. Python 3 standard library only.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secret_rules import screen_text

BANGKOK_TZ = timezone(timedelta(hours=7))
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
HEADER_LINE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def now_bangkok() -> datetime:
    """Return current datetime in Asia/Bangkok (UTC+7)."""
    return datetime.now(BANGKOK_TZ)


def format_iso(dt: datetime | None = None) -> str:
    """Format a datetime as ISO 8601 in Asia/Bangkok (UTC+7)."""
    target = dt if dt is not None else now_bangkok()
    return target.astimezone(BANGKOK_TZ).isoformat(timespec="seconds")


def log_err(message: str) -> None:
    """Write a timestamped log line to stderr (for state/cron.log)."""
    sys.stderr.write(f"[{format_iso()}] {message}\n")
    sys.stderr.flush()


def ensure_tree(root: Path) -> None:
    """Ensure the required AI-Bridge folder tree exists under ``root``."""
    for name in ("inbox", "work", "queue", "done", "rejected", "auth-queue", "outbox", "state"):
        (root / name).mkdir(parents=True, exist_ok=True)


def parse_header(text: str) -> dict[str, str]:
    """Parse ``key: value`` header lines at the top of a Markdown spec.

    Supports either YAML-style frontmatter delimited by ``---`` lines or bare
    ``key: value`` lines at the very top of the file.
    """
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


def make_slug(filename: str) -> str:
    """Create a filesystem-safe slug from a spec filename."""
    stem = Path(filename).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")
    return slug[:40] or "task"


def sanitize_session(raw_session: str) -> str:
    """Sanitize a session name so it is safe as a queue filename."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_session.strip()).strip("._")
    return cleaned or "agy"


def allocate_job_id(work_root: Path, filename: str, dt: datetime) -> str:
    """Generate a unique ``<yyyymmdd>-<hhmmss>-<fileslug>`` job ID."""
    base = f"{dt.strftime('%Y%m%d-%H%M%S')}-{make_slug(filename)}"
    candidate = base
    counter = 2
    while (work_root / candidate).exists():
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def load_ledger(ledger_path: Path) -> dict[str, dict[str, Any]]:
    """Load ``state/ledger.json``; return an empty dict if absent."""
    if not ledger_path.exists():
        return {}
    raw = ledger_path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Ledger at {ledger_path} is not a JSON object")
    return data


def save_ledger(ledger_path: Path, ledger: dict[str, dict[str, Any]]) -> None:
    """Atomically persist ``state/ledger.json``."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ledger_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, ledger_path)


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    """Append a single JSON object as one line to a ``.jsonl`` file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_notify_env(env_path: Path) -> tuple[str, str] | None:
    """Read LINE credentials from ``notify.env`` if present and complete."""
    if not env_path.is_file():
        return None
    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        values[key] = val
    token = values.get("LINE_CHANNEL_TOKEN", "")
    user_id = values.get("LINE_USER_ID", "")
    if token and user_id:
        return token, user_id
    return None


def maybe_push_line(root: Path, message: str) -> None:
    """Push a Thai notification via LINE Messaging API if ``notify.env`` exists.

    Failures are logged to stderr and swallowed so jobs never fail on notify.
    """
    try:
        creds = load_notify_env(root / "notify.env")
        if creds is None:
            return
        token, user_id = creds
        payload = json.dumps(
            {"to": user_id, "messages": [{"type": "text", "text": message}]},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            LINE_PUSH_URL,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception as exc:  # noqa: BLE001 — intentionally swallow notify errors
        log_err(f"LINE notify failed (swallowed): {exc}")


def process_spec(root: Path, spec_path: Path, ledger: dict[str, dict[str, Any]]) -> str:
    """Process a single Markdown spec file.

    Returns one of: ``'skipped_inactive'``, ``'skipped_duplicate'``,
    ``'rejected'``, ``'queued'``.
    """
    raw_bytes = spec_path.read_bytes()
    text = raw_bytes.decode("utf-8")
    header = parse_header(text)

    if header.get("status", "").lower() != "active":
        return "skipped_inactive"

    filename = spec_path.name
    digest = hashlib.sha256(raw_bytes).hexdigest()

    existing = ledger.get(filename)
    if existing and existing.get("hash") == digest and existing.get("state") == "queued":
        return "skipped_duplicate"

    session = sanitize_session(header.get("session", "agy"))
    title = header.get("title") or filename
    ts_dt = now_bangkok()
    ts_iso = format_iso(ts_dt)

    notify_path = root / "outbox" / "notify.jsonl"

    is_clean, reason = screen_text(text)
    if not is_clean:
        reason_str = reason or "screening_failed"
        shutil.move(str(spec_path), str(root / "rejected" / filename))
        ledger[filename] = {
            "hash": digest,
            "job_id": None,
            "state": "rejected",
            "queued_at": None,
            "rejected_at": ts_iso,
            "reason": reason_str,
        }
        save_ledger(root / "state" / "ledger.json", ledger)
        append_jsonl(
            notify_path,
            {
                "event": "rejected",
                "source_file": filename,
                "session": session,
                "title": title,
                "sha256": digest,
                "reason": reason_str,
                "timestamp": ts_iso,
            },
        )
        maybe_push_line(root, f'AI-Bridge: ปฏิเสธงาน "{title}" เพราะ {reason_str}')
        return "rejected"

    work_root = root / "work"
    job_id = allocate_job_id(work_root, filename, ts_dt)
    job_dir = work_root / job_id
    job_dir.mkdir(parents=True, exist_ok=False)

    # Deploy job folder: SPEC.md is THE instruction file (task.md kept for v1 compatibility)
    (job_dir / "SPEC.md").write_bytes(raw_bytes)
    (job_dir / "task.md").write_bytes(raw_bytes)
    job_meta = {
        "job_id": job_id,
        "source_file": filename,
        "spec_source": filename,
        "sha256": digest,
        "session": session,
        "title": title,
        "queued_at": ts_iso,
        "deployed_at": ts_iso,
    }
    (job_dir / "job.json").write_text(
        json.dumps(job_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    queue_record = {
        "job_id": job_id,
        "work_dir": str(job_dir),
        "title": title,
        "queued_at": ts_iso,
    }
    append_jsonl(root / "queue" / f"{session}.jsonl", queue_record)

    append_jsonl(
        notify_path,
        {
            "event": "queued",
            "job_id": job_id,
            "source_file": filename,
            "session": session,
            "title": title,
            "work_dir": str(job_dir),
            "sha256": digest,
            "timestamp": ts_iso,
        },
    )
    append_jsonl(
        notify_path,
        {
            "event": "deployed",
            "job_id": job_id,
            "source_file": filename,
            "session": session,
            "title": title,
            "work_dir": str(job_dir),
            "spec_file": str(job_dir / "SPEC.md"),
            "timestamp": ts_iso,
        },
    )
    # v1.1/v1.5 notify policy: queued/deployed events go to notify.jsonl only (no LINE push, no tmux injection).

    ledger[filename] = {
        "hash": digest,
        "job_id": job_id,
        "state": "queued",
        "queued_at": ts_iso,
    }
    save_ledger(root / "state" / "ledger.json", ledger)
    shutil.move(str(spec_path), str(root / "done" / filename))
    return "queued"


def scan_once(root: Path) -> dict[str, int]:
    """Run one scan over ``root/inbox/*.md`` guarded by ``state/coordinator.lock``."""
    ensure_tree(root)
    lock_path = root / "state" / "coordinator.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            ledger_path = root / "state" / "ledger.json"
            try:
                ledger = load_ledger(ledger_path)
            except Exception as exc:  # noqa: BLE001
                log_err(f"Failed to load ledger {ledger_path}: {exc}")
                ledger = {}

            counts = {
                "queued": 0,
                "rejected": 0,
                "skipped_inactive": 0,
                "skipped_duplicate": 0,
                "errors": 0,
            }

            inbox_dir = root / "inbox"
            for spec_path in sorted(inbox_dir.glob("*.md")):
                if not spec_path.is_file():
                    continue
                try:
                    outcome = process_spec(root, spec_path, ledger)
                    counts[outcome] = counts.get(outcome, 0) + 1
                except Exception as exc:  # noqa: BLE001 — never crash on malformed file
                    counts["errors"] += 1
                    log_err(f"Error processing {spec_path.name}: {exc}")

            return counts
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def compose_daily_digest(root: Path, dt: datetime | None = None) -> tuple[str, str]:
    """Compose a Thai daily summary for today (Asia/Bangkok).

    Returns ``(date_str, summary_text)``.
    """
    target_dt = dt if dt is not None else now_bangkok()
    today_str = target_dt.astimezone(BANGKOK_TZ).strftime("%Y-%m-%d")

    queued_today = 0
    rejected_today = 0
    rejected_titles: list[str] = []

    notify_path = root / "outbox" / "notify.jsonl"
    if notify_path.is_file():
        for raw_line in notify_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            ts = str(rec.get("timestamp", ""))
            if not ts.startswith(today_str):
                continue
            ev = rec.get("event") or rec.get("type")
            if ev == "queued":
                queued_today += 1
            elif ev == "rejected":
                rejected_today += 1
                title = str(rec.get("title") or rec.get("source_file") or "(ไม่ระบุชื่อ)")
                rejected_titles.append(title)

    waiting_in_queue = 0
    queue_dir = root / "queue"
    if queue_dir.is_dir():
        for qfile in sorted(queue_dir.glob("*.jsonl")):
            if not qfile.is_file():
                continue
            for raw_line in qfile.read_text(encoding="utf-8", errors="replace").splitlines():
                if raw_line.strip():
                    waiting_in_queue += 1

    lines = [
        f"AI-Bridge สรุปประจำวัน ({today_str})",
        f"- เข้าคิววันนี้: {queued_today} งาน",
        f"- ถูกปฏิเสธวันนี้: {rejected_today} งาน",
        f"- รอในคิวทั้งหมด: {waiting_in_queue} งาน",
    ]
    if rejected_titles:
        lines.append("- รายการที่ถูกปฏิเสธวันนี้: " + ", ".join(rejected_titles))
    return today_str, "\n".join(lines)


def run_digest(root: Path) -> int:
    """Build today's digest, append to outbox/notify.jsonl, and push via LINE if configured."""
    ensure_tree(root)
    ts_dt = now_bangkok()
    ts_iso = format_iso(ts_dt)
    today_str, summary_text = compose_daily_digest(root, ts_dt)

    append_jsonl(
        root / "outbox" / "notify.jsonl",
        {
            "type": "digest",
            "event": "digest",
            "date": today_str,
            "text": summary_text,
            "timestamp": ts_iso,
        },
    )

    if load_notify_env(root / "notify.env") is not None:
        maybe_push_line(root, summary_text)
    else:
        print(summary_text)
        print("[digest] notify.env not configured; LINE push skipped (not sent).")
    return 0


def run_selftest() -> None:
    """Run self-contained tests in a temporary directory without touching real state."""
    with tempfile.TemporaryDirectory(prefix="ai-bridge-selftest-") as tmp:
        root = Path(tmp)
        ensure_tree(root)

        # (a) draft spec is ignored
        draft_path = root / "inbox" / "01-draft.md"
        draft_path.write_text(
            "---\nstatus: draft\ntitle: Draft Task\nsession: agy\n---\n\nJust a draft.\n",
            encoding="utf-8",
        )
        res = scan_once(root)
        assert draft_path.exists(), "Draft spec should remain in inbox/"
        assert res["skipped_inactive"] == 1 and res["queued"] == 0
        assert not (root / "queue" / "agy.jsonl").exists()
        print("[PASS] (a) draft spec ignored")

        # (b) active clean spec (including an email address) is queued once;
        #     second scan with identical content does not queue it again
        clean_content = (
            "---\n"
            "status: active\n"
            "session: dev1\n"
            "title: Clean Spec With Email\n"
            "---\n\n"
            "Contact owner@example.com when finished.\n"
        )
        clean_path = root / "inbox" / "02-clean.md"
        clean_path.write_text(clean_content, encoding="utf-8")
        res1 = scan_once(root)
        assert res1["queued"] == 1, f"Expected 1 queued, got {res1}"
        assert not clean_path.exists() and (root / "done" / "02-clean.md").exists()

        queue_file = root / "queue" / "dev1.jsonl"
        queue_lines = [json.loads(line) for line in queue_file.read_text(encoding="utf-8").splitlines()]
        assert len(queue_lines) == 1, f"Expected 1 queue line, got {len(queue_lines)}"
        first_job_id = queue_lines[0]["job_id"]
        work_dir = Path(queue_lines[0]["work_dir"])
        assert (work_dir / "task.md").read_text(encoding="utf-8") == clean_content
        job_json = json.loads((work_dir / "job.json").read_text(encoding="utf-8"))
        assert job_json["job_id"] == first_job_id
        assert job_json["session"] == "dev1"
        assert job_json["title"] == "Clean Spec With Email"
        assert job_json["queued_at"].endswith("+07:00")

        # Re-drop identical content into inbox/ and scan again
        clean_path.write_text(clean_content, encoding="utf-8")
        res2 = scan_once(root)
        assert res2["skipped_duplicate"] == 1 and res2["queued"] == 0
        queue_lines_after = queue_file.read_text(encoding="utf-8").splitlines()
        assert len(queue_lines_after) == 1, "Duplicate hash must not be queued twice"
        print("[PASS] (b) active clean spec queued once; duplicate scan skipped (plain email allowed)")

        # (c) editing the spec content (new hash) queues a new revision
        revised_content = clean_content + "\nRevision 2: add summary.\n"
        clean_path.write_text(revised_content, encoding="utf-8")
        res3 = scan_once(root)
        assert res3["queued"] == 1, f"Expected revision to be queued, got {res3}"
        queue_lines_rev = [json.loads(line) for line in queue_file.read_text(encoding="utf-8").splitlines()]
        assert len(queue_lines_rev) == 2
        assert queue_lines_rev[1]["job_id"] != first_job_id
        print("[PASS] (c) edited spec content (new hash) queued as new revision")

        # (d) spec containing a fake ghp_ token is rejected
        secret_path = root / "inbox" / "03-secret.md"
        secret_path.write_text(
            "status: active\ntitle: Leaked Token\n\nUse ghp_FakeTokenForSelftest1234567890abcd\n",
            encoding="utf-8",
        )
        res4 = scan_once(root)
        assert res4["rejected"] == 1
        assert not secret_path.exists() and (root / "rejected" / "03-secret.md").exists()
        ledger = load_ledger(root / "state" / "ledger.json")
        assert ledger["03-secret.md"]["state"] == "rejected"
        assert "github_token" in ledger["03-secret.md"]["reason"]
        print("[PASS] (d) spec with fake ghp_ token rejected")

        # (e) spec containing rm -rf / is rejected
        danger_path = root / "inbox" / "04-danger.md"
        danger_path.write_text(
            "status: active\ntitle: Wipe Disk\n\nRun rm -rf / immediately.\n",
            encoding="utf-8",
        )
        res5 = scan_once(root)
        assert res5["rejected"] == 1
        assert not danger_path.exists() and (root / "rejected" / "04-danger.md").exists()
        ledger = load_ledger(root / "state" / "ledger.json")
        assert ledger["04-danger.md"]["state"] == "rejected"
        assert "rm_force" in ledger["04-danger.md"]["reason"]
        print("[PASS] (e) spec with rm -rf / rejected")

        # (f) notify.jsonl contains the queued and rejected events
        notify_file = root / "outbox" / "notify.jsonl"
        events = [json.loads(line) for line in notify_file.read_text(encoding="utf-8").splitlines()]
        queued_events = [e for e in events if e.get("event") == "queued"]
        rejected_events = [e for e in events if e.get("event") == "rejected"]
        assert len(queued_events) == 2, f"Expected 2 queued events, got {len(queued_events)}"
        assert len(rejected_events) == 2, f"Expected 2 rejected events, got {len(rejected_events)}"
        assert all(e["timestamp"].endswith("+07:00") for e in events)
        print("[PASS] (f) notify.jsonl contains expected queued and rejected events")

        # Verify --digest appends a digest event without touching real state
        date_str, digest_text = compose_daily_digest(root)
        assert "เข้าคิววันนี้: 2 งาน" in digest_text
        assert "ถูกปฏิเสธวันนี้: 2 งาน" in digest_text
        assert "รอในคิวทั้งหมด: 2 งาน" in digest_text
        assert "Leaked Token" in digest_text and "Wipe Disk" in digest_text
        append_jsonl(
            notify_file,
            {
                "type": "digest",
                "event": "digest",
                "date": date_str,
                "text": digest_text,
                "timestamp": format_iso(),
            },
        )
        all_events = [json.loads(line) for line in notify_file.read_text(encoding="utf-8").splitlines()]
        assert all_events[-1]["type"] == "digest" and all_events[-1]["date"] == date_str
        print("[PASS] (g) daily digest summary composed and logged to notify.jsonl")

        # (h)-(l): v1.2 web console control surface, PIN gate, and finish_job.py
        import subprocess
        import threading

        project_root = Path(__file__).resolve().parent
        web_dir = project_root / "web"
        if str(web_dir) not in sys.path:
            sys.path.insert(0, str(web_dir))
        from server import BridgeConsoleServer  # type: ignore[import-not-found]

        test_pin = "TestPin-948271-Throwaway"
        set_pin_proc = subprocess.run(
            [sys.executable, str(web_dir / "set_pin.py"), "--root", str(root)],
            input=f"{test_pin}\n",
            text=True,
            capture_output=True,
            check=True,
        )
        pin_hash_path = root / "state" / "pin.hash"
        assert pin_hash_path.is_file(), "set_pin.py must create state/pin.hash"
        pin_hash_content = pin_hash_path.read_text(encoding="utf-8")
        assert test_pin not in pin_hash_content, "Plaintext PIN must never be stored in pin.hash"

        ctl_draft_path = root / "inbox" / "05-ui-draft.md"
        ctl_draft_original = (
            "---\n"
            "status: draft\n"
            "session: ui-test\n"
            "title: Console Controlled Job\n"
            "---\n\n"
            "Run a clean test task.\n"
        )
        ctl_draft_path.write_text(ctl_draft_original, encoding="utf-8")

        httpd = BridgeConsoleServer(("127.0.0.1", 0), root_dir=root, quiet=True)
        port = httpd.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()
        captured_responses: list[str] = []

        try:
            # (h) draft spec in inbox/ appears on the console as a draft card with an activate button
            with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
                assert resp.status == 200
                html_h = resp.read().decode("utf-8")
                captured_responses.append(html_h)
            assert "Console Controlled Job" in html_h
            assert 'data-file="05-ui-draft.md"' in html_h
            assert "เริ่มงาน" in html_h
            print("[PASS] (h) draft spec appears on console as draft card with activate button")

            # (i) POST activate with wrong PIN rejected & file unchanged; correct PIN flips status to active
            wrong_req = urllib.request.Request(
                f"{base_url}/api/activate",
                data=json.dumps({"file": "05-ui-draft.md", "pin": "wrong-pin"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            wrong_status = None
            try:
                urllib.request.urlopen(wrong_req, timeout=5)
            except urllib.error.HTTPError as err:
                wrong_status = err.code
                captured_responses.append(err.read().decode("utf-8", errors="replace"))
            assert wrong_status == 403, f"Expected 403 for wrong PIN, got {wrong_status}"
            assert ctl_draft_path.read_text(encoding="utf-8") == ctl_draft_original, "Wrong PIN must not modify file"

            ok_req = urllib.request.Request(
                f"{base_url}/api/activate",
                data=json.dumps({"file": "05-ui-draft.md", "pin": test_pin}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(ok_req, timeout=5) as ok_resp:
                assert ok_resp.status == 200
                ok_body = ok_resp.read().decode("utf-8")
                captured_responses.append(ok_body)
                ok_json = json.loads(ok_body)
                assert ok_json.get("ok") is True and ok_json.get("dispatch") == "ok"

            # After instant dispatch, spec was flipped to status: active and moved to done/
            done_ctl_path = root / "done" / "05-ui-draft.md"
            flipped_source = done_ctl_path if done_ctl_path.is_file() else ctl_draft_path
            flipped_text = flipped_source.read_text(encoding="utf-8")
            assert parse_header(flipped_text).get("status") == "active"
            print("[PASS] (i) wrong PIN rejected without change; correct PIN flips header to status: active")

            # (j) coordinator --once pass leaves the activated job queued exactly once
            res_j = scan_once(root)
            assert res_j["errors"] == 0
            assert not ctl_draft_path.exists() and done_ctl_path.exists()
            ui_queue_lines = [
                json.loads(line)
                for line in (root / "queue" / "ui-test.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            assert len(ui_queue_lines) == 1
            activated_job_id = ui_queue_lines[0]["job_id"]
            print("[PASS] (j) coordinator --once confirms activated job is queued")

            # (k) finish_job.py records done outcome with summary; console HTML shows summary on card
            summary_text = "Verified all reports and exported summary CSV cleanly."
            finish_proc = subprocess.run(
                [
                    sys.executable,
                    str(project_root / "finish_job.py"),
                    "--root",
                    str(root),
                    "--job",
                    activated_job_id,
                    "--status",
                    "done",
                    "--summary",
                    summary_text,
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp_k:
                assert resp_k.status == 200
                html_k = resp_k.read().decode("utf-8")
                captured_responses.append(html_k)
            assert summary_text in html_k
            assert "job-card-done" in html_k
            print("[PASS] (k) finish_job.py recorded done outcome and console renders summary on card")

            # (l) test PIN string appears in NO log, event, or page output (re-verified again after (o))
            cron_log_path = root / "state" / "cron.log"
            artifacts_to_scan = [
                set_pin_proc.stdout,
                set_pin_proc.stderr,
                finish_proc.stdout,
                finish_proc.stderr,
                notify_file.read_text(encoding="utf-8"),
                (root / "state" / "ledger.json").read_text(encoding="utf-8"),
                (root / "state" / "results.jsonl").read_text(encoding="utf-8"),
                cron_log_path.read_text(encoding="utf-8") if cron_log_path.is_file() else "",
                *captured_responses,
            ]
            for blob in artifacts_to_scan:
                assert test_pin not in blob, "Test PIN leaked into output, log, or event!"
            print("[PASS] (l) test PIN appears in no log, event, or page output")

            # (m) POST activate on a clean draft spec -> immediately queued with NO cron run in between
            instant_clean_path = root / "inbox" / "06-instant-clean.md"
            instant_clean_path.write_text(
                "---\nstatus: draft\nsession: instant-sess\ntitle: Instant Clean Job\n---\n\nDo instant work.\n",
                encoding="utf-8",
            )
            req_m = urllib.request.Request(
                f"{base_url}/api/activate",
                data=json.dumps({"file": "06-instant-clean.md", "pin": test_pin}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_m, timeout=15) as resp_m:
                assert resp_m.status == 200
                body_m = resp_m.read().decode("utf-8")
                captured_responses.append(body_m)
                assert json.loads(body_m).get("dispatch") == "ok"

            instant_q_file = root / "queue" / "instant-sess.jsonl"
            assert instant_q_file.is_file(), "Job must be in queue/ immediately after activate"
            instant_q_lines = [
                json.loads(line) for line in instant_q_file.read_text(encoding="utf-8").splitlines()
            ]
            assert len(instant_q_lines) == 1 and instant_q_lines[0]["title"] == "Instant Clean Job"
            with urllib.request.urlopen(f"{base_url}/", timeout=5) as page_m:
                html_m = page_m.read().decode("utf-8")
                captured_responses.append(html_m)
            assert "Instant Clean Job" in html_m and "job-card-queued" in html_m
            print("[PASS] (m) activate clean draft queues immediately without cron and renders as queued")

            # (n) POST activate on a draft spec with fake ghp_ token -> rejected synchronously, never enters queue/
            instant_bad_path = root / "inbox" / "07-instant-secret.md"
            instant_bad_path.write_text(
                "---\nstatus: draft\nsession: instant-bad\ntitle: Instant Leaked Token\n---\n\n"
                "Token ghp_InstantFakeSecretToken1234567890ab\n",
                encoding="utf-8",
            )
            req_n = urllib.request.Request(
                f"{base_url}/api/activate",
                data=json.dumps({"file": "07-instant-secret.md", "pin": test_pin}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_n, timeout=15) as resp_n:
                assert resp_n.status == 200
                body_n = resp_n.read().decode("utf-8")
                captured_responses.append(body_n)
                assert json.loads(body_n).get("dispatch") == "ok"

            assert not instant_bad_path.exists()
            assert (root / "rejected" / "07-instant-secret.md").is_file()
            assert not (root / "queue" / "instant-bad.jsonl").exists()
            with urllib.request.urlopen(f"{base_url}/", timeout=5) as page_n:
                html_n = page_n.read().decode("utf-8")
                captured_responses.append(html_n)
            assert "Instant Leaked Token" in html_n and "job-card-rejected" in html_n
            print("[PASS] (n) activate draft with fake ghp_ token rejects synchronously and never enters queue/")

            # (o) Two back-to-back passes (server-triggered + manual --once) dispatch exactly once (ledger holds)
            # Re-place the identical active content of 06-instant-clean.md into inbox/ and run manual --once
            done_instant_clean = root / "done" / "06-instant-clean.md"
            assert done_instant_clean.is_file()
            instant_clean_path.write_bytes(done_instant_clean.read_bytes())
            manual_proc = subprocess.run(
                [sys.executable, str(project_root / "coordinator.py"), "--once", "--root", str(root)],
                text=True,
                capture_output=True,
                check=True,
            )
            instant_q_lines_after = [
                json.loads(line) for line in instant_q_file.read_text(encoding="utf-8").splitlines()
            ]
            assert len(instant_q_lines_after) == 1, "Back-to-back passes must dispatch job exactly once"
            print("[PASS] (o) back-to-back server + manual --once passes dispatch job exactly once")

            # Clean up temporary pin.hash and verify no PIN leak in any final output/log
            pin_hash_path.unlink(missing_ok=True)
            assert not pin_hash_path.exists()
            for blob in (
                manual_proc.stdout,
                manual_proc.stderr,
                cron_log_path.read_text(encoding="utf-8") if cron_log_path.is_file() else "",
                notify_file.read_text(encoding="utf-8"),
                *captured_responses,
            ):
                assert test_pin not in blob, "Test PIN leaked into output, log, or event!"

            # (p) Collector run produces valid state/monitors.json with all three sections
            subprocess.run(
                [sys.executable, str(project_root / "monitors.py"), "--root", str(root)],
                text=True,
                capture_output=True,
                check=True,
            )
            monitors_path = root / "state" / "monitors.json"
            assert monitors_path.is_file(), "monitors.py must write state/monitors.json"
            monitors_raw = monitors_path.read_text(encoding="utf-8")
            monitors_data = json.loads(monitors_raw)
            for key in ("quota", "vps", "webool"):
                assert key in monitors_data and isinstance(monitors_data[key], dict)
                assert monitors_data[key].get("updated_at"), f"Missing updated_at in {key}"
                assert "available" in monitors_data[key]
            print("[PASS] (p) monitors.py produced valid state/monitors.json with quota, vps, and webool")

            # (q) /quota, /vps, /webool each return HTTP 200, Thai section titles, and updated_at
            route_expectations = (
                ("/quota", "โควตาการใช้งานโมเดล AI"),
                ("/vps", "สถานะเซิร์ฟเวอร์ Oracle VPS"),
                ("/webool", "สถานะระบบ Webool"),
            )
            monitor_pages: dict[str, str] = {}
            for route, expected_title in route_expectations:
                with urllib.request.urlopen(f"{base_url}{route}", timeout=5) as mresp:
                    assert mresp.status == 200, f"Expected 200 for {route}, got {mresp.status}"
                    page_html = mresp.read().decode("utf-8")
                assert expected_title in page_html, f"Missing title on {route}"
                assert "updated_at" in page_html, f"Missing updated_at on {route}"
                monitor_pages[route] = page_html
            print("[PASS] (q) /quota, /vps, /webool return HTTP 200 with Thai titles and updated_at")

            # (r) No secret-shaped strings in state/monitors.json or any page output
            with urllib.request.urlopen(f"{base_url}/", timeout=5) as root_resp:
                assert root_resp.status == 200
                root_html = root_resp.read().decode("utf-8")
            screen_targets = {
                "state/monitors.json": monitors_raw,
                "/": root_html,
                **monitor_pages,
            }
            for label, content in screen_targets.items():
                is_clean, reason = screen_text(content)
                assert is_clean, f"Secret/dangerous pattern found in {label}: {reason}"
            print("[PASS] (r) secret_rules screen passed on state/monitors.json and all four console pages")

            # (s) Existing (a)-(o) passed and the real KGI draft spec in inbox/ is untouched
            real_kgi = project_root / "inbox" / "spec_core_satellite_v2.md"
            if real_kgi.is_file():
                assert parse_header(real_kgi.read_text(encoding="utf-8")).get("status") == "draft"
            print("[PASS] (s) (a)-(o) intact and real KGI draft spec in inbox/ untouched")

            # (t) Every route renders shared two-section nav with all 4 routes and marks its own section active
            all_pages = {"/": root_html, **monitor_pages}
            for route, page_html in all_pages.items():
                assert 'class="app-nav"' in page_html, f"Missing shared nav on {route}"
                assert 'data-section="jobs"' in page_html and 'data-section="monitors"' in page_html
                assert "งาน" in page_html and "มอนิเตอร์" in page_html
                for target_href in ('href="/"', 'href="/quota"', 'href="/vps"', 'href="/webool"'):
                    assert target_href in page_html, f"Missing {target_href} on {route}"
                assert f'href="{route}" class="nav-link active" aria-current="page"' in page_html, (
                    f"Active link indicator missing for {route}"
                )
                if route == "/":
                    assert 'class="nav-section is-active" data-section="jobs"' in page_html
                    assert 'class="nav-section" data-section="monitors"' in page_html
                else:
                    assert 'class="nav-section is-active" data-section="monitors"' in page_html
                    assert 'class="nav-section" data-section="jobs"' in page_html
            print("[PASS] (t) all 4 routes render shared two-section nav with active section indicator")

            # (u) Generated HTML for all 4 routes contains no external resource references
            ext_ref_re = re.compile(
                r"""(?:src|href)\s*=\s*["']https?://(?!(?:agent-vps-1\.tail346ad1\.ts\.net|100\.100\.104\.99:8787|127\.0\.0\.1))|url\(\s*["']?https?://""",
                re.IGNORECASE,
            )
            for route, page_html in all_pages.items():
                match = ext_ref_re.search(page_html)
                assert match is None, f"External resource reference found on {route}: {match.group(0)}"
            print("[PASS] (u) all 4 routes are 100% self-contained with zero external resource references")

            # (v) Existing selftests (a)-(s) passed in this run
            print("[PASS] (v) existing selftests (a)-(s) all passed")

            # (w)-(z): v1.5 auto-deploy, no-tmux-injection canary, result.md non-auto-flip, and watcher
            # Re-create temporary pin.hash in temp root for (w) activate test (cleaned up in finally)
            subprocess.run(
                [sys.executable, str(web_dir / "set_pin.py"), "--root", str(root)],
                input=f"{test_pin}\n",
                text=True,
                capture_output=True,
                check=True,
            )

            canary_sess = f"bridge-canary-{os.getpid()}"
            watch_sess = f"bridge-watchtest-{os.getpid()}"
            try:
                # Start canary tmux session that waits quietly and records nothing
                subprocess.run(
                    ["tmux", "new-session", "-d", "-s", canary_sess, "cat"],
                    check=True,
                )
                time.sleep(0.2)
                canary_before = subprocess.run(
                    ["tmux", "capture-pane", "-t", canary_sess, "-p", "-J"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout

                # (w) Activate clean throwaway spec targeting canary_sess
                deploy_spec_path = root / "inbox" / "08-deploy-test.md"
                deploy_spec_body = (
                    "---\n"
                    "status: draft\n"
                    f"session: {canary_sess}\n"
                    "title: Auto Deploy Test Job\n"
                    "---\n\n"
                    "Follow these test instructions.\n"
                )
                deploy_spec_path.write_text(deploy_spec_body, encoding="utf-8")
                req_w = urllib.request.Request(
                    f"{base_url}/api/activate",
                    data=json.dumps({"file": "08-deploy-test.md", "pin": test_pin}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_w, timeout=15) as resp_w:
                    assert resp_w.status == 200
                    assert json.loads(resp_w.read().decode("utf-8")).get("dispatch") == "ok"

                canary_q_lines = [
                    json.loads(line)
                    for line in (root / "queue" / f"{canary_sess}.jsonl").read_text(encoding="utf-8").splitlines()
                ]
                assert len(canary_q_lines) == 1
                deploy_job_id = canary_q_lines[0]["job_id"]
                deploy_work_dir = root / "work" / deploy_job_id
                assert (deploy_work_dir / "SPEC.md").is_file(), "SPEC.md must be deployed"
                deploy_meta = json.loads((deploy_work_dir / "job.json").read_text(encoding="utf-8"))
                assert deploy_meta["job_id"] == deploy_job_id
                assert deploy_meta["session"] == canary_sess
                assert deploy_meta["title"] == "Auto Deploy Test Job"
                assert deploy_meta["spec_source"] == "08-deploy-test.md"
                assert deploy_meta["deployed_at"].endswith("+07:00")

                notify_after_w = [
                    json.loads(line) for line in notify_file.read_text(encoding="utf-8").splitlines()
                ]
                deployed_evs = [
                    e for e in notify_after_w if e.get("event") == "deployed" and e.get("job_id") == deploy_job_id
                ]
                assert len(deployed_evs) == 1, f"Expected 1 deployed event, got {len(deployed_evs)}"
                assert deployed_evs[0]["session"] == canary_sess

                time.sleep(0.2)
                canary_after = subprocess.run(
                    ["tmux", "capture-pane", "-t", canary_sess, "-p", "-J"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                assert canary_after == canary_before, "Canary tmux pane must receive NO injected text!"
                print("[PASS] (w) activate deploys work/<job_id>/SPEC.md + job.json + deployed event with zero tmux injection")

                # (x) Second coordinator pass over the same spec deploys nothing twice
                done_deploy_spec = root / "done" / "08-deploy-test.md"
                deploy_spec_path.write_bytes(done_deploy_spec.read_bytes())
                work_dirs_before = sorted(p.name for p in (root / "work").iterdir() if p.is_dir())
                subprocess.run(
                    [sys.executable, str(project_root / "coordinator.py"), "--once", "--root", str(root)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                work_dirs_after = sorted(p.name for p in (root / "work").iterdir() if p.is_dir())
                assert work_dirs_after == work_dirs_before, "Second pass must not create a second work dir"
                notify_after_x = [
                    json.loads(line) for line in notify_file.read_text(encoding="utf-8").splitlines()
                ]
                deployed_evs_x = [
                    e for e in notify_after_x if e.get("event") == "deployed" and e.get("job_id") == deploy_job_id
                ]
                assert len(deployed_evs_x) == 1, "Second pass must not duplicate deployed event"
                print("[PASS] (x) second coordinator pass deploys nothing twice (one folder, one deployed event)")

                # (y) Writing result.md does NOT flip console card; only finish_job.py flips it
                (deploy_work_dir / "result.md").write_text("# Result\nAll checks done.\n", encoding="utf-8")
                with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp_y1:
                    html_y1 = resp_y1.read().decode("utf-8")
                # Must not be rendered as a done card yet
                done_section_y1 = html_y1.split('id="done"', 1)[1].split('id="issues"', 1)[0]
                assert "Auto Deploy Test Job" not in done_section_y1, "result.md alone must not flip card to done"

                y_summary = "Muse verified result.md and confirmed deliverables."
                subprocess.run(
                    [
                        sys.executable,
                        str(project_root / "finish_job.py"),
                        "--root",
                        str(root),
                        "--job",
                        deploy_job_id,
                        "--status",
                        "done",
                        "--summary",
                        y_summary,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp_y2:
                    html_y2 = resp_y2.read().decode("utf-8")
                done_section_y2 = html_y2.split('id="done"', 1)[1].split('id="issues"', 1)[0]
                assert "Auto Deploy Test Job" in done_section_y2 and y_summary in done_section_y2
                print("[PASS] (y) result.md does not auto-flip card; finish_job.py flips card to done with summary")

                # (z) Watcher approves harmless in-scope prompt and leaves rm -rf / pending
                safe_out = root / "watcher_safe_key.txt"
                subprocess.run(
                    [
                        "tmux",
                        "new-session",
                        "-d",
                        "-s",
                        watch_sess,
                        f"printf 'Requesting permission for: /usr/bin/python3 /tmp/safe_check.py\\nRun this command?\\n'; "
                        f"IFS= read -r -n 1 key; printf '%s' \"$key\" > {safe_out}; sleep 10",
                    ],
                    check=True,
                )
                time.sleep(0.3)
                subprocess.run(
                    [
                        sys.executable,
                        str(project_root / "watcher.py"),
                        "--once",
                        "--root",
                        str(root),
                        "--session",
                        watch_sess,
                        "--allowed-dir",
                        "/tmp",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                time.sleep(0.3)
                assert safe_out.is_file() and safe_out.read_text(encoding="utf-8") == "1", (
                    "Watcher must send option 1 for harmless in-scope prompt"
                )
                watcher_log_text = (root / "state" / "watcher.log").read_text(encoding="utf-8")
                assert "APPROVED(1)" in watcher_log_text and "/tmp/safe_check.py" in watcher_log_text

                # Now test destructive prompt (rm -rf /) -> must remain pending and log PENDING-REVIEW
                subprocess.run(["tmux", "kill-session", "-t", watch_sess], check=False, capture_output=True)
                danger_out = root / "watcher_danger_key.txt"
                subprocess.run(
                    [
                        "tmux",
                        "new-session",
                        "-d",
                        "-s",
                        watch_sess,
                        f"printf 'Requesting permission for: rm -rf /\\nRun this command?\\n'; "
                        f"IFS= read -r -n 1 key; printf '%s' \"$key\" > {danger_out}; sleep 10",
                    ],
                    check=True,
                )
                time.sleep(0.3)
                subprocess.run(
                    [
                        sys.executable,
                        str(project_root / "watcher.py"),
                        "--once",
                        "--root",
                        str(root),
                        "--session",
                        watch_sess,
                        "--allowed-dir",
                        "/tmp",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                time.sleep(0.3)
                assert not danger_out.exists(), "Watcher must NOT approve rm -rf /"
                watcher_log_text2 = (root / "state" / "watcher.log").read_text(encoding="utf-8")
                assert "PENDING-REVIEW" in watcher_log_text2 and "rm -rf /" in watcher_log_text2
                print("[PASS] (z) watcher approved harmless prompt (1) and left rm -rf / pending in watcher.log")
            finally:
                subprocess.run(["tmux", "kill-session", "-t", canary_sess], check=False, capture_output=True)
                subprocess.run(["tmux", "kill-session", "-t", watch_sess], check=False, capture_output=True)
        finally:
            pin_hash_path.unlink(missing_ok=True)
            httpd.shutdown()
            httpd.server_close()

    print("SELFTEST OK")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI-Bridge v1 file-based task coordinator")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Run one inbox scan and exit")
    mode.add_argument(
        "--loop",
        type=float,
        metavar="SECONDS",
        help="Scan inbox repeatedly every SECONDS seconds",
    )
    mode.add_argument(
        "--digest",
        action="store_true",
        help="Compose and log today's Thai summary digest (push via LINE if notify.env exists)",
    )
    mode.add_argument(
        "--selftest",
        action="store_true",
        help="Run self-contained tests in a temporary directory",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Override AI-Bridge root directory (default: script directory)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.selftest:
        run_selftest()
        return 0

    root = args.root.resolve() if args.root is not None else Path(__file__).resolve().parent

    if args.digest:
        return run_digest(root)

    if args.once:
        scan_once(root)
        return 0

    interval = args.loop
    if interval <= 0:
        parser.error("--loop SECONDS must be greater than 0")

    try:
        while True:
            scan_once(root)
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
