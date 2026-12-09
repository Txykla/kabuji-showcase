#!/usr/bin/env python3
"""AI-Bridge v1.3 monitor collector (Python 3 standard library only).

Collects verified read-only metrics for three console views:
- ``quota``  : AI model 5-hour & weekly quota via ``agy usage --json``
- ``vps``    : Local Oracle VPS metrics (/proc/loadavg, /proc/meminfo,
               /proc/uptime, disk_usage) + ~/projects/oracle-monitor/report.json
- ``webool`` : Production HTTPS probe, staging localhost:8001/health probe,
               staging release symlink, and git metadata of the Webool clone

HARD RULE: Never opens, parses, or displays any .env, .env,
conf/token.txt, token file, or secret-bearing log. Screens every section with
``secret_rules.screen_text`` before writing ``state/monitors.json``.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secret_rules import screen_text

BANGKOK_TZ = timezone(timedelta(hours=7))
DEFAULT_ROOT = Path(__file__).resolve().parent

AGY_BIN_CANDIDATES = (
    Path("/home/ubuntu/.local/bin/agy"),
)
ORACLE_REPORT_PATH = Path("/home/ubuntu/projects/oracle-monitor/report.json")
WEBOOL_PROD_URL = "https://example.com/"
WEBOOL_STAGE_HEALTH_URL = "http://127.0.0.1:8001/health"
WEBOOL_STAGING_CURRENT = Path("/home/ubuntu/apps/webool-staging/current")
WEBOOL_GIT_REPO = Path("/home/ubuntu/actions-runner/_work/Webool_api/Webool_api")

VPS_CAPS = {
    "instances": 1,
    "shape": "VM.Standard.A1.Flex",
    "ocpu": 4,
    "ram_gb": 24,
    "storage_gb": 200,
    "source": "static guardrail config (BRIEF5.md)",
}

UNMEASURABLE_TH = "วัดจากเครื่องนี้ไม่ได้"


def now_bangkok_iso() -> str:
    return datetime.now(BANGKOK_TZ).isoformat(timespec="seconds")


def utc_iso_to_bangkok(raw: str) -> str:
    if not raw or raw.startswith("1970-01-01"):
        return "ยังไม่เริ่มนับรอบ (เต็ม 100%)"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(BANGKOK_TZ).strftime("%Y-%m-%d %H:%M +07:00")
    except ValueError:
        return raw


def find_agy_bin() -> str | None:
    for cand in AGY_BIN_CANDIDATES:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("agy")


def collect_quota() -> dict[str, Any]:
    ts = now_bangkok_iso()
    agy_bin = find_agy_bin()
    section: dict[str, Any] = {
        "updated_at": ts,
        "available": False,
        "source": "agy usage --json",
        "groups": [],
        "unmeasurable": [
            {
                "label": "รายละเอียดค่าใช้จ่ายรายบทสนทนา / แพ็กเกจเว็บ",
                "value": UNMEASURABLE_TH,
                "source": "no local non-secret source",
            }
        ],
    }

    if not agy_bin:
        section["error"] = "agy binary not found"
        return section

    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0:
            section["error"] = f"agy usage exited with code {proc.returncode}"
            return section
        data = json.loads(proc.stdout)
        groups_raw = data.get("command", {}).get("data", {}).get("groups", [])
        groups: list[dict[str, Any]] = []
        for grp in groups_raw:
            if not isinstance(grp, dict):
                continue
            buckets: list[dict[str, Any]] = []
            for b in grp.get("buckets", []):
                if not isinstance(b, dict):
                    continue
                frac = b.get("remaining_fraction")
                pct = round(float(frac) * 100.0, 1) if isinstance(frac, (int, float)) else None
                window = str(b.get("window") or "")
                window_th = "รอบ 5 ชั่วโมง" if window == "5h" else ("รอบรายสัปดาห์" if window == "weekly" else window)
                buckets.append(
                    {
                        "id": str(b.get("id") or ""),
                        "window": window,
                        "window_label": window_th,
                        "name": str(b.get("name") or ""),
                        "remaining_pct": pct,
                        "reset_at": utc_iso_to_bangkok(str(b.get("reset_time") or "")),
                        "source": "agy usage --json",
                    }
                )
            groups.append(
                {
                    "name": str(grp.get("name") or "Unknown"),
                    "buckets": buckets,
                }
            )
        section["groups"] = groups
        section["available"] = bool(groups)
        if not groups:
            section["error"] = "agy usage returned no quota groups"
    except subprocess.TimeoutExpired:
        section["error"] = "agy usage timed out"
    except Exception as exc:  # noqa: BLE001
        section["error"] = f"agy usage failed: {exc}"

    return section


def read_meminfo() -> dict[str, Any]:
    mem: dict[str, int] = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        k, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            # /proc/meminfo values are in KiB
            mem[k.strip()] = int(parts[0]) * 1024
    total = mem.get("MemTotal", 0)
    avail = mem.get("MemAvailable", mem.get("MemFree", 0))
    used = max(total - avail, 0)
    pct = round((used / total) * 100.0, 1) if total > 0 else None
    return {
        "total_bytes": total,
        "used_bytes": used,
        "available_bytes": avail,
        "total_gb": round(total / (1024**3), 2),
        "used_gb": round(used / (1024**3), 2),
        "available_gb": round(avail / (1024**3), 2),
        "used_pct": pct,
        "source": "/proc/meminfo",
    }


def read_uptime_text() -> tuple[int, str]:
    raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
    secs = int(float(raw))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts: list[str] = []
    if days:
        parts.append(f"{days} วัน")
    if hours or days:
        parts.append(f"{hours} ชม.")
    parts.append(f"{mins} นาที")
    return secs, " ".join(parts)


def collect_vps() -> dict[str, Any]:
    ts = now_bangkok_iso()
    section: dict[str, Any] = {
        "updated_at": ts,
        "available": True,
        "caps": VPS_CAPS,
        "unmeasurable": [
            {
                "label": "เครดิตคงเหลือ OCI แบบเรียลไทม์ / ค่าใช้จ่าย egress สด",
                "value": UNMEASURABLE_TH,
                "source": "OCI usage API lags ~24h and exposes no direct remaining-credit endpoint",
            }
        ],
    }

    # Load average
    try:
        la = Path("/proc/loadavg").read_text(encoding="utf-8").split()[:3]
        section["loadavg"] = {
            "1m": float(la[0]),
            "5m": float(la[1]),
            "15m": float(la[2]),
            "ocpu_count": os.cpu_count() or 0,
            "source": "/proc/loadavg + os.cpu_count()",
        }
    except Exception as exc:  # noqa: BLE001
        section["loadavg"] = {"available": False, "error": str(exc), "source": "/proc/loadavg"}

    # Memory
    try:
        section["memory"] = read_meminfo()
    except Exception as exc:  # noqa: BLE001
        section["memory"] = {"available": False, "error": str(exc), "source": "/proc/meminfo"}

    # Disk
    try:
        du = shutil.disk_usage("/")
        section["disk"] = {
            "mount": "/",
            "total_gb": round(du.total / (1024**3), 2),
            "used_gb": round(du.used / (1024**3), 2),
            "free_gb": round(du.free / (1024**3), 2),
            "used_pct": round((du.used / du.total) * 100.0, 1) if du.total else None,
            "source": "shutil.disk_usage('/')",
        }
    except Exception as exc:  # noqa: BLE001
        section["disk"] = {"available": False, "error": str(exc), "source": "shutil.disk_usage('/')"}

    # Uptime
    try:
        secs, text = read_uptime_text()
        section["uptime"] = {
            "seconds": secs,
            "text": text,
            "source": "/proc/uptime",
        }
    except Exception as exc:  # noqa: BLE001
        section["uptime"] = {"available": False, "error": str(exc), "source": "/proc/uptime"}

    # Oracle monitor daily report (non-secret JSON summary)
    if ORACLE_REPORT_PATH.is_file():
        try:
            rep = json.loads(ORACLE_REPORT_PATH.read_text(encoding="utf-8"))
            trial = rep.get("trial") if isinstance(rep.get("trial"), dict) else {}
            section["oracle_cost"] = {
                "available": True,
                "generated_at": str(rep.get("generated_at_local") or rep.get("generated_at_utc") or ""),
                "currency": str(rep.get("currency") or "SGD"),
                "total_cost": rep.get("total_cost"),
                "through_date_utc": str(rep.get("query", {}).get("through_date_utc") or ""),
                "trial_start": str(trial.get("start_date") or ""),
                "trial_end": str(trial.get("end_date") or ""),
                "estimated_remaining_credit": trial.get("estimated_remaining_credit"),
                "is_estimate": bool(trial.get("is_estimate", True)),
                "source": "~/projects/oracle-monitor/report.json",
            }
        except Exception as exc:  # noqa: BLE001
            section["oracle_cost"] = {
                "available": False,
                "error": str(exc),
                "source": "~/projects/oracle-monitor/report.json",
            }
    else:
        section["oracle_cost"] = {
            "available": False,
            "value": UNMEASURABLE_TH,
            "source": "~/projects/oracle-monitor/report.json (not found)",
        }

    return section


def probe_http(url: str, timeout: float = 8.0) -> dict[str, Any]:
    t0 = time.monotonic()
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "AI-Bridge-Monitor/1.3"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = resp.status
            # Do not read/display body contents (status code + latency only)
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "available": True,
            "ok": 200 <= status_code < 400,
            "status_code": status_code,
            "latency_ms": elapsed_ms,
            "url": url,
            "source": f"HTTP GET {url}",
        }
    except urllib.error.HTTPError as err:
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "available": True,
            "ok": False,
            "status_code": err.code,
            "latency_ms": elapsed_ms,
            "url": url,
            "source": f"HTTP GET {url}",
        }
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "available": False,
            "ok": False,
            "status_code": None,
            "latency_ms": elapsed_ms,
            "error": str(exc),
            "url": url,
            "source": f"HTTP GET {url}",
        }


def collect_webool_git() -> dict[str, Any]:
    if not (WEBOOL_GIT_REPO / ".git").exists():
        return {
            "available": False,
            "value": UNMEASURABLE_TH,
            "source": f"git metadata ({WEBOOL_GIT_REPO} not found)",
        }
    try:
        def run_git(*args: str) -> str:
            res = subprocess.run(
                ["git", "-C", str(WEBOOL_GIT_REPO), *args],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            return res.stdout.strip()

        branch = run_git("rev-parse", "--abbrev-ref", "HEAD")
        commit = run_git("rev-parse", "--short", "HEAD")
        commit_time = run_git("log", "-1", "--format=%cI")
        porcelain = run_git("status", "--porcelain")
        dirty = bool(porcelain)
        return {
            "available": True,
            "branch": branch,
            "commit": commit,
            "commit_time": commit_time,
            "working_tree": "dirty" if dirty else "clean",
            "source": f"git metadata ({WEBOOL_GIT_REPO})",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "error": str(exc),
            "source": f"git metadata ({WEBOOL_GIT_REPO})",
        }


def collect_webool() -> dict[str, Any]:
    ts = now_bangkok_iso()
    release_name: str | None = None
    if WEBOOL_STAGING_CURRENT.is_symlink():
        try:
            release_name = Path(os.readlink(WEBOOL_STAGING_CURRENT)).name
        except OSError:
            release_name = None

    return {
        "updated_at": ts,
        "available": True,
        "production": probe_http(WEBOOL_PROD_URL, timeout=8.0),
        "staging": probe_http(WEBOOL_STAGE_HEALTH_URL, timeout=5.0),
        "staging_release": {
            "available": release_name is not None,
            "release": release_name or UNMEASURABLE_TH,
            "source": str(WEBOOL_STAGING_CURRENT),
        },
        "git": collect_webool_git(),
        "unmeasurable": [
            {
                "label": "วันหมดอายุโทเค็นโบรกเกอร์ / สถานะคีย์ API",
                "value": UNMEASURABLE_TH,
                "source": "ไม่มีแหล่งข้อมูลที่ไม่ใช่ความลับบนเครื่องนี้ (ไม่อ่าน .env / .env / conf/token.txt)",
            }
        ],
    }


def screen_section(name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Screen a monitor section with secret_rules; redact if anything trips."""
    serialized = json.dumps(data, ensure_ascii=False)
    is_clean, reason = screen_text(serialized)
    if is_clean:
        return data
    return {
        "updated_at": data.get("updated_at") or now_bangkok_iso(),
        "available": False,
        "error": f"redacted_by_secret_screen ({reason})",
        "source": f"{name} (redacted)",
    }


def collect_all(root: Path) -> dict[str, Any]:
    snapshot = {
        "schema_version": 1,
        "generated_at": now_bangkok_iso(),
        "quota": screen_section("quota", collect_quota()),
        "vps": screen_section("vps", collect_vps()),
        "webool": screen_section("webool", collect_webool()),
    }

    final_text = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    is_clean, reason = screen_text(final_text)
    if not is_clean:
        # Defense in depth: never write a snapshot that fails secret screening
        fallback = {
            "schema_version": 1,
            "generated_at": now_bangkok_iso(),
            "quota": {"updated_at": now_bangkok_iso(), "available": False, "error": f"redacted ({reason})"},
            "vps": {"updated_at": now_bangkok_iso(), "available": False, "error": f"redacted ({reason})"},
            "webool": {"updated_at": now_bangkok_iso(), "available": False, "error": f"redacted ({reason})"},
        }
        snapshot = fallback
        final_text = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"

    state_dir = root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    out_path = state_dir / "monitors.json"
    tmp_path = state_dir / f".monitors.json.tmp.{os.getpid()}"
    tmp_path.write_text(final_text, encoding="utf-8")
    os.replace(tmp_path, out_path)
    return snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI-Bridge v1.3 monitor collector")
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="AI-Bridge root directory (default: project root)",
    )
    args = parser.parse_args(argv)
    collect_all(args.root.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
