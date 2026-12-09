"""Secret and destructive-command screening rules for AI-Bridge v1.

Adapted from reference/scripts/secret_rules.py in the MIT-licensed repository:
https://github.com/Naovaf1/ai-bridge-coordinator (Copyright (c) 2026 NAOVAF).

Deviations from the reference rules per BRIEF.md:
- Plain email addresses are NOT rejected (the owner legitimately mentions
  emails in task specs).
- Added explicit JWT-shaped token detection and ``dd if=`` destructive command
  detection.
- Focused secret rules on credential-shaped strings rather than public-repo
  metadata (such as private IPs or Windows user paths).
"""
from __future__ import annotations

import re

# (compiled pattern, label) — credential-shaped strings that must be rejected.
SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private_key"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}\b"), "github_token"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"), "api_key"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "aws_access_key"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "jwt_token"),
    (re.compile(r"(?i)\bpassw(?:or)?d\s*[:=]\s*['\"]?\S{8,}['\"]?"), "password"),
    (
        re.compile(
            r"(?i)\b(?:api[_-]?key|client[_-]?secret|access[_-]?token|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+=]{12,}['\"]?"
        ),
        "generic_secret",
    ),
]

# Destructive shell/SQL instructions a task spec must never smuggle in.
DANGEROUS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r"), "rm_force"),
    (re.compile(r"(?i)\b(?:del|erase)\s+/[fsq]|\b(?:rd|rmdir)\s+/s"), "windows_delete"),
    (
        re.compile(r"(?i)\bremove-item\b[^\n]*(?:-recurse[^\n]*-force|-force[^\n]*-recurse)"),
        "powershell_delete",
    ),
    (re.compile(r"(?i)\bformat\s+[a-z]:|\bmkfs(?:\.[a-z0-9]+)?\b|\bdiskpart\b"), "format_disk"),
    (re.compile(r"(?i)\bdd\s+if="), "dd_raw_write"),
    (re.compile(r"(?i)\bshutdown\b[^\n]*\s(?:/s|/r|-h|-r)\b"), "shutdown"),
    (re.compile(r"(?i)\bdrop\s+(?:table|database|schema)\b|\btruncate\s+table\b"), "drop_database"),
    (re.compile(r"(?i)\bgit\s+push\b[^\n]*(?:--force\b|\s-f\b)"), "git_force_push"),
    (re.compile(r":\(\)\s*\{.*\}\s*;:"), "fork_bomb"),
    (
        re.compile(r"(?i)\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|zsh|python[0-9.]*|powershell)\b"),
        "pipe_to_shell",
    ),
]


def find_secrets(text: str) -> list[tuple[str, str]]:
    """Return ``(label, matched_text)`` for every secret-shaped value found."""
    hits: list[tuple[str, str]] = []
    for pattern, label in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((label, match.group(0)))
    return hits


def find_dangerous(text: str) -> list[tuple[str, str]]:
    """Return ``(label, matched_text)`` for destructive instructions found."""
    hits: list[tuple[str, str]] = []
    for pattern, label in DANGEROUS_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((label, match.group(0)))
    return hits


def screen_text(text: str) -> tuple[bool, str | None]:
    """Screen spec text for secrets and destructive commands.

    Returns ``(True, None)`` if clean, or ``(False, reason)`` if rejected.
    """
    reasons: list[str] = []
    secret_labels = sorted({label for label, _ in find_secrets(text)})
    if secret_labels:
        reasons.append("secret:" + ",".join(secret_labels))
    dangerous_labels = sorted({label for label, _ in find_dangerous(text)})
    if dangerous_labels:
        reasons.append("dangerous:" + ",".join(dangerous_labels))
    if reasons:
        return False, "; ".join(reasons)
    return True, None
