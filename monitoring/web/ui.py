"""AI-Bridge v1.4 modern dark-CRM UI renderer (Python 3 stdlib only, self-contained).

Renders all four console routes (``/``, ``/quota``, ``/vps``, ``/webool``)
inside one shared two-section navigation shell (``งาน`` and ``มอนิเตอร์``)
with zero external CDN, font, or JS dependencies.
"""
from __future__ import annotations

import html
from typing import Any


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_badge(state: str) -> str:
    lower = state.lower()
    if lower == "draft":
        return '<span class="badge badge-slate">draft</span>'
    if lower == "queued":
        return '<span class="badge badge-amber">queued</span>'
    if lower == "working":
        return '<span class="badge badge-blue">working</span>'
    if lower == "done":
        return '<span class="badge badge-green">done</span>'
    if lower == "rejected":
        return '<span class="badge badge-red">rejected</span>'
    if lower == "failed":
        return '<span class="badge badge-red">failed</span>'
    if lower in ("digest", "activated", "deployed"):
        return f'<span class="badge badge-teal">{esc(lower)}</span>'
    return f'<span class="badge badge-neutral">{esc(state)}</span>'


# Crisp inline SVGs (16x16, zero external assets)
ICON_JOBS = (
    '<svg class="nav-ico" viewBox="0 0 20 20" fill="none" aria-hidden="true">'
    '<rect x="3" y="4" width="14" height="3" rx="1.5" fill="currentColor"/>'
    '<rect x="3" y="9" width="14" height="3" rx="1.5" fill="currentColor" opacity="0.8"/>'
    '<rect x="3" y="14" width="9" height="3" rx="1.5" fill="currentColor" opacity="0.6"/>'
    "</svg>"
)
ICON_QUOTA = (
    '<svg class="nav-ico" viewBox="0 0 20 20" fill="none" aria-hidden="true">'
    '<circle cx="10" cy="10" r="7" stroke="currentColor" stroke-width="1.8"/>'
    '<path d="M10 10L14.5 6.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
    '<circle cx="10" cy="10" r="1.5" fill="currentColor"/>'
    "</svg>"
)
ICON_VPS = (
    '<svg class="nav-ico" viewBox="0 0 20 20" fill="none" aria-hidden="true">'
    '<rect x="3" y="3.5" width="14" height="5" rx="1.5" stroke="currentColor" stroke-width="1.6"/>'
    '<rect x="3" y="11.5" width="14" height="5" rx="1.5" stroke="currentColor" stroke-width="1.6"/>'
    '<circle cx="6.5" cy="6" r="1" fill="currentColor"/>'
    '<circle cx="6.5" cy="14" r="1" fill="currentColor"/>'
    "</svg>"
)
ICON_WEBOOL = (
    '<svg class="nav-ico" viewBox="0 0 20 20" fill="none" aria-hidden="true">'
    '<path d="M3 13.5L7.5 9L10.5 12L17 5.5" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M13.5 5.5H17V9" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>"
)


SHARED_CSS = """
    :root {
      --bg: #0b1117;
      --surface: #0f1722;
      --card: #131c28;
      --card-elev: #182332;
      --card-hover: #1d2b3d;
      --border: rgba(148, 163, 184, 0.14);
      --border-strong: rgba(148, 163, 184, 0.24);
      --accent: #14b8a6;
      --accent-btn: #0f766e;
      --accent-btn-hover: #0d9488;
      --accent-soft: rgba(20, 184, 166, 0.14);
      --text: #f1f5f9;
      --text-2: #cbd5e1;
      --muted: #94a3b8;
      --subtle: #64748b;
      --amber-bg: rgba(245, 158, 11, 0.16);
      --amber-fg: #fbbf24;
      --red-bg: rgba(239, 68, 68, 0.16);
      --red-fg: #f87171;
      --green-bg: rgba(34, 197, 94, 0.16);
      --green-fg: #4ade80;
      --blue-bg: rgba(59, 130, 246, 0.18);
      --blue-fg: #60a5fa;
      --slate-bg: rgba(148, 163, 184, 0.16);
      --slate-fg: #cbd5e1;
      --radius: 12px;
      --radius-sm: 8px;
      --shadow: 0 4px 20px rgba(0, 0, 0, 0.28);
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, "SF Pro Text", "Segoe UI", Roboto, "Loma", "Noto Sans Thai", sans-serif;
      line-height: 1.55;
      -webkit-font-smoothing: antialiased;
    }
    a { color: inherit; }

    /* App Shell Layout */
    .app-shell {
      display: flex;
      min-height: 100vh;
    }
    .sidebar {
      width: 256px;
      flex: 0 0 256px;
      background: var(--surface);
      border-right: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      position: sticky;
      top: 0;
      height: 100vh;
      padding: 20px 16px;
      gap: 20px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 4px 8px;
    }
    .brand-mark {
      width: 34px;
      height: 34px;
      border-radius: 10px;
      background: linear-gradient(135deg, #0f766e, #14b8a6);
      display: flex;
      align-items: center;
      justify-content: center;
      color: #ffffff;
      font-weight: 800;
      font-size: 15px;
      letter-spacing: -0.5px;
      box-shadow: 0 4px 12px rgba(20, 184, 166, 0.25);
      flex-shrink: 0;
    }
    .brand-title {
      font-size: 16px;
      font-weight: 700;
      color: var(--text);
      line-height: 1.2;
    }
    .brand-sub {
      font-size: 11px;
      color: var(--muted);
      letter-spacing: 0.2px;
    }

    /* Shared Two-Section Navigation */
    .app-nav {
      display: flex;
      flex-direction: column;
      gap: 18px;
      flex: 1;
    }
    .nav-section {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .nav-section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 10px 4px;
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.7px;
      color: var(--subtle);
    }
    .nav-section.is-active .nav-section-head {
      color: var(--accent);
    }
    .nav-section-dot {
      width: 6px;
      height: 6px;
      border-radius: 999px;
      background: transparent;
    }
    .nav-section.is-active .nav-section-dot {
      background: var(--accent);
      box-shadow: 0 0 8px rgba(20, 184, 166, 0.7);
    }
    .nav-link {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 10px 12px;
      border-radius: var(--radius-sm);
      text-decoration: none;
      font-size: 14px;
      font-weight: 500;
      color: var(--text-2);
      border: 1px solid transparent;
      transition: background 150ms ease, color 150ms ease, border-color 150ms ease;
    }
    .nav-link:hover {
      background: rgba(148, 163, 184, 0.08);
      color: var(--text);
    }
    .nav-link.active {
      background: var(--accent-soft);
      color: #5eead4;
      border-color: rgba(20, 184, 166, 0.30);
      font-weight: 600;
    }
    .nav-ico {
      width: 17px;
      height: 17px;
      flex-shrink: 0;
      opacity: 0.85;
    }
    .nav-link.active .nav-ico {
      opacity: 1;
      color: var(--accent);
    }
    .sidebar-foot {
      border-top: 1px solid var(--border);
      padding: 12px 10px 2px;
      font-size: 12px;
      color: var(--muted);
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .live-dot {
      width: 8px;
      height: 8px;
      border-radius: 999px;
      background: var(--accent);
      box-shadow: 0 0 8px rgba(20, 184, 166, 0.7);
      flex-shrink: 0;
    }

    /* Main Content Area */
    .main-area {
      flex: 1;
      min-width: 0;
      padding: 28px 32px 56px;
      max-width: 1280px;
    }
    .page-header {
      display: flex;
      flex-wrap: wrap;
      align-items: flex-end;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 24px;
      padding-bottom: 18px;
      border-bottom: 1px solid var(--border);
    }
    .page-kicker {
      font-size: 12px;
      font-weight: 600;
      color: var(--accent);
      letter-spacing: 0.4px;
      margin-bottom: 4px;
    }
    .page-header h1 {
      margin: 0;
      font-size: 24px;
      font-weight: 700;
      letter-spacing: -0.2px;
      color: var(--text);
    }
    .page-meta {
      font-size: 13px;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }

    /* Alerts & Banners */
    #status-banner {
      display: none;
      margin-bottom: 18px;
      padding: 12px 16px;
      border-radius: var(--radius-sm);
      font-size: 14px;
      font-weight: 600;
    }
    #status-banner.err {
      display: block;
      background: var(--red-bg);
      color: var(--red-fg);
      border: 1px solid rgba(239, 68, 68, 0.35);
    }
    #status-banner.ok {
      display: block;
      background: var(--green-bg);
      color: var(--green-fg);
      border: 1px solid rgba(34, 197, 94, 0.35);
    }
    .stale-banner {
      background: var(--amber-bg);
      color: var(--amber-fg);
      border: 1px solid rgba(245, 158, 11, 0.35);
      border-radius: var(--radius);
      padding: 16px 20px;
      margin-bottom: 22px;
      font-weight: 600;
    }

    /* KPI Stat Grids */
    .stats-grid-6 {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 24px;
    }
    .stats-grid-4 {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 24px;
    }
    .stat-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 16px 18px;
      box-shadow: var(--shadow);
      transition: border-color 150ms ease, transform 150ms ease;
    }
    .stat-card:hover {
      border-color: var(--border-strong);
    }
    .stat-label {
      font-size: 12px;
      font-weight: 500;
      color: var(--muted);
      margin-bottom: 8px;
    }
    .stat-value {
      font-size: 26px;
      font-weight: 700;
      color: var(--text);
      line-height: 1.15;
      font-variant-numeric: tabular-nums;
    }
    .stat-sub {
      font-size: 12px;
      color: var(--muted);
      margin-top: 6px;
      font-variant-numeric: tabular-nums;
    }

    /* Two-column Section Grid */
    .two-col {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 20px;
      margin-bottom: 22px;
    }
    .two-col > .card {
      margin-bottom: 0;
    }

    /* Section Cards */
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      margin-bottom: 22px;
      overflow: hidden;
    }
    .card-header {
      padding: 15px 20px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      background: rgba(255, 255, 255, 0.015);
    }
    .card-header h2 {
      margin: 0;
      font-size: 15px;
      font-weight: 700;
      color: var(--text);
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .count-pill {
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
      background: rgba(148, 163, 184, 0.12);
      padding: 2px 9px;
      border-radius: 999px;
      font-variant-numeric: tabular-nums;
    }

    /* Job Cards */
    .job-cards {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 14px;
      padding: 18px 20px;
    }
    .job-card {
      background: var(--card-elev);
      border: 1px solid var(--border);
      border-left: 3px solid var(--accent);
      border-radius: 10px;
      padding: 15px 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      transition: background 150ms ease, border-color 150ms ease;
    }
    .job-card:hover {
      background: var(--card-hover);
      border-color: var(--border-strong);
    }
    .job-card-draft { border-left-color: #94a3b8; }
    .job-card-queued { border-left-color: #f59e0b; }
    .job-card-working { border-left-color: #3b82f6; }
    .job-card-done { border-left-color: #22c55e; }
    .job-card-rejected, .job-card-failed { border-left-color: #ef4444; }
    .job-card-top {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 10px;
    }
    .job-title {
      font-weight: 600;
      font-size: 15px;
      color: var(--text);
      line-height: 1.4;
    }
    .job-meta {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      font-size: 12px;
      color: var(--muted);
    }
    .job-summary {
      background: rgba(11, 17, 23, 0.55);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 10px 12px;
      font-size: 13px;
      color: var(--text-2);
      white-space: pre-wrap;
    }
    .job-card-bottom {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-top: 2px;
      padding-top: 8px;
      border-top: 1px solid rgba(148, 163, 184, 0.08);
    }
    .job-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .btn-activate {
      background: var(--accent-btn);
      color: #ffffff;
      border: 1px solid rgba(20, 184, 166, 0.4);
      border-radius: var(--radius-sm);
      padding: 8px 16px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      min-height: 36px;
      transition: background 150ms ease, transform 100ms ease;
    }
    .btn-activate:hover:not(:disabled) {
      background: var(--accent-btn-hover);
    }
    .btn-activate:active:not(:disabled) {
      transform: translateY(1px);
    }
    .btn-activate:disabled {
      background: rgba(148, 163, 184, 0.14);
      border-color: transparent;
      color: var(--subtle);
      cursor: not-allowed;
    }
    .pin-note {
      font-size: 12px;
      color: var(--muted);
    }

    /* Tables */
    .table-wrap { overflow-x: auto; }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 14px;
    }
    th {
      text-align: left;
      padding: 11px 18px;
      background: rgba(15, 23, 34, 0.6);
      color: var(--muted);
      font-weight: 600;
      font-size: 12px;
      letter-spacing: 0.2px;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }
    td {
      padding: 12px 18px;
      border-bottom: 1px solid var(--border);
      vertical-align: middle;
      color: var(--text-2);
    }
    tbody tr:hover td {
      background: rgba(148, 163, 184, 0.035);
    }
    tr:last-child td { border-bottom: none; }
    .group-row td {
      background: rgba(20, 184, 166, 0.06);
      font-weight: 600;
      font-size: 13px;
      color: var(--text);
    }
    .cell-title { font-weight: 600; color: var(--text); }
    .sub-file {
      font-size: 12px;
      color: var(--muted);
      font-weight: 400;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      margin-top: 2px;
    }
    .mono {
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 12.5px;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .muted { color: var(--muted); font-size: 12px; font-weight: 400; }

    /* Pills & Badges */
    .session-pill {
      display: inline-block;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      background: var(--accent-soft);
      color: #5eead4;
      border: 1px solid rgba(20, 184, 166, 0.22);
    }
    .badge {
      display: inline-block;
      padding: 2px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      white-space: nowrap;
    }
    .badge-slate { background: var(--slate-bg); color: var(--slate-fg); }
    .badge-amber { background: var(--amber-bg); color: var(--amber-fg); }
    .badge-blue { background: var(--blue-bg); color: var(--blue-fg); }
    .badge-green { background: var(--green-bg); color: var(--green-fg); }
    .badge-red { background: var(--red-bg); color: var(--red-fg); }
    .badge-teal { background: var(--accent-soft); color: #5eead4; }
    .badge-neutral { background: rgba(148, 163, 184, 0.14); color: var(--text-2); }
    .reason-text { font-size: 12px; color: var(--muted); margin-left: 6px; }
    .empty-cell {
      text-align: center;
      color: var(--subtle);
      padding: 24px 16px;
      font-size: 13.5px;
    }

    /* Progress Bars (Monitors) */
    .bar-track {
      width: 140px;
      height: 8px;
      background: rgba(148, 163, 184, 0.16);
      border-radius: 999px;
      overflow: hidden;
      display: inline-block;
      vertical-align: middle;
      margin-right: 10px;
    }
    .bar-fill {
      height: 100%;
      background: linear-gradient(90deg, #0f766e, #14b8a6);
      border-radius: 999px;
    }

    /* Timeline */
    .timeline { list-style: none; margin: 0; padding: 0; }
    .timeline-item {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 12px;
      padding: 12px 20px;
      border-bottom: 1px solid var(--border);
      font-size: 13.5px;
    }
    .timeline-item:last-child { border-bottom: none; }
    .timeline-time { color: var(--muted); min-width: 190px; }
    .timeline-title { flex: 1; min-width: 200px; color: var(--text-2); }
    .timeline-empty { text-align: center; color: var(--subtle); padding: 24px 16px; }

    /* Responsive: iPad & iPhone */
    @media (max-width: 1120px) {
      .stats-grid-6 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .two-col { grid-template-columns: 1fr; }
    }
    @media (max-width: 900px) {
      .app-shell { flex-direction: column; }
      .sidebar {
        width: 100%;
        flex: none;
        height: auto;
        position: sticky;
        top: 0;
        z-index: 30;
        border-right: none;
        border-bottom: 1px solid var(--border);
        padding: 12px 14px;
        gap: 10px;
        background: rgba(15, 23, 34, 0.96);
        backdrop-filter: blur(10px);
      }
      .brand { padding: 0; }
      .sidebar-foot { display: none; }
      .app-nav {
        flex-direction: row;
        flex-wrap: wrap;
        gap: 10px;
        align-items: center;
      }
      .nav-section {
        flex-direction: row;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;
        background: rgba(148, 163, 184, 0.06);
        border: 1px solid var(--border);
        border-radius: 10px;
        padding: 4px 6px;
      }
      .nav-section.is-active {
        border-color: rgba(20, 184, 166, 0.35);
        background: rgba(20, 184, 166, 0.08);
      }
      .nav-section-head {
        padding: 0 6px;
        font-size: 11px;
      }
      .nav-section-dot { display: none; }
      .nav-link {
        padding: 7px 11px;
        font-size: 13px;
        min-height: 36px;
      }
      .main-area {
        padding: 18px 14px 40px;
      }
      .page-header h1 { font-size: 20px; }
      .stats-grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 560px) {
      .stats-grid-6 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .stats-grid-4 { grid-template-columns: 1fr; }
      .job-cards { grid-template-columns: 1fr; padding: 14px; }
      .card-header { padding: 13px 15px; }
      th, td { padding: 10px 12px; }
      .timeline-item { padding: 11px 14px; }
      .timeline-time { min-width: 0; width: 100%; font-size: 11.5px; }
    }
"""


def render_app_shell(
    *,
    active_route: str,
    page_title: str,
    doc_title: str,
    section_kicker: str,
    subtitle: str,
    body_html: str,
    extra_script: str = "",
) -> str:
    """Render the shared two-section dark-CRM layout shell for every console page."""
    jobs_active = active_route == "/"
    monitors_active = active_route in ("/quota", "/vps", "/webool")

    def link(href: str, label: str, icon: str) -> str:
        is_cur = active_route == href
        cls = "nav-link active" if is_cur else "nav-link"
        aria = ' aria-current="page"' if is_cur else ""
        return f'<a href="{href}" class="{cls}"{aria}>{icon}<span>{esc(label)}</span></a>'

    jobs_sec_cls = "nav-section is-active" if jobs_active else "nav-section"
    mon_sec_cls = "nav-section is-active" if monitors_active else "nav-section"

    return f"""<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="30">
  <title>{esc(doc_title)}</title>
  <style>{SHARED_CSS}</style>
</head>
<body>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-mark">AB</div>
        <div>
          <div class="brand-title">AI-Bridge Console</div>
          <div class="brand-sub">v1.4 Control &amp; Monitor</div>
        </div>
      </div>

      <nav class="app-nav" aria-label="เมนูหลัก">
        <div class="{jobs_sec_cls}" data-section="jobs">
          <div class="nav-section-head"><span>งาน</span><span class="nav-section-dot"></span></div>
          {link("/", "ศูนย์ควบคุมงาน", ICON_JOBS)}
        </div>

        <div class="{mon_sec_cls}" data-section="monitors">
          <div class="nav-section-head"><span>มอนิเตอร์</span><span class="nav-section-dot"></span></div>
          {link("/quota", "โควตาโมเดล", ICON_QUOTA)}
          {link("/vps", "เซิร์ฟเวอร์ VPS", ICON_VPS)}
          {link("/webool", "ระบบ Webool", ICON_WEBOOL)}
        </div>
      </nav>

      <div class="sidebar-foot">
        <span class="live-dot"></span>
        <span>รีเฟรชอัตโนมัติทุก 30 วินาที</span>
      </div>
    </aside>

    <main class="main-area">
      <header class="page-header">
        <div>
          <div class="page-kicker">{esc(section_kicker)}</div>
          <h1>{esc(page_title)}</h1>
        </div>
        <div class="page-meta">{esc(subtitle)}</div>
      </header>
      {body_html}
    </main>
  </div>
  {extra_script}
</body>
</html>
"""


def render_job_cards(cards: list[dict[str, Any]], status: str, pin_configured: bool) -> str:
    if not cards:
        return '<div class="empty-cell">ยังไม่มีรายการ</div>'

    parts: list[str] = ['<div class="job-cards">']
    for card in cards:
        title = esc(card.get("title") or "-")
        session = esc(card.get("session") or "agy")
        source_file = esc(card.get("source_file") or card.get("filename") or "-")
        job_id = card.get("job_id")
        ts = esc(card.get("timestamp") or "-")
        summary = card.get("summary") or card.get("note") or ""

        meta_bits = [f'<span class="session-pill">{session}</span>', f'<span class="mono">{source_file}</span>']
        if job_id:
            meta_bits.append(f'<span class="mono muted">{esc(job_id)}</span>')

        summary_html = f'<div class="job-summary">{esc(summary)}</div>' if summary else ""

        action_html = ""
        if status == "draft":
            fname = str(card.get("filename") or "")
            if pin_configured:
                action_html = (
                    '<div class="job-actions">'
                    f'<button type="button" class="btn-activate" data-file="{esc(fname)}" '
                    'onclick="activateDraft(this)">เริ่มงาน</button>'
                    "</div>"
                )
            else:
                action_html = (
                    '<div class="job-actions">'
                    '<button type="button" class="btn-activate" disabled '
                    'title="ยังไม่ได้ตั้งค่า PIN">เริ่มงาน</button>'
                    '<span class="pin-note">ยังไม่ได้ตั้งค่า PIN (รัน web/set_pin.py บนเครื่อง)</span>'
                    "</div>"
                )

        parts.append(
            f'<article class="job-card job-card-{esc(status)}">'
            '<div class="job-card-top">'
            f'<div class="job-title">{title}</div>'
            f'{render_badge(status)}'
            "</div>"
            f'<div class="job-meta">{" ".join(meta_bits)}</div>'
            f"{summary_html}"
            '<div class="job-card-bottom">'
            f'<span class="mono muted">{ts}</span>'
            f"{action_html}"
            "</div>"
            "</article>"
        )
    parts.append("</div>")
    return "".join(parts)


ACTIVATE_SCRIPT = """<script>
    function showBanner(msg, isOk) {
      var el = document.getElementById("status-banner");
      el.textContent = msg;
      el.className = isOk ? "ok" : "err";
    }
    function activateDraft(btn) {
      var filename = btn.getAttribute("data-file");
      var pin = window.prompt("กรอก PIN เพื่อเริ่มงาน: " + filename);
      if (pin === null) return;
      btn.disabled = true;
      fetch("/api/activate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file: filename, pin: pin })
      })
      .then(function(resp) {
        return resp.json().then(function(data) { return { status: resp.status, data: data }; });
      })
      .then(function(res) {
        if (res.status === 200 && res.data && res.data.ok) {
          showBanner("เปิดใช้งานงานแล้ว กำลังรีเฟรชหน้า...", true);
          window.location.reload();
        } else {
          btn.disabled = false;
          showBanner((res.data && res.data.error) || "ไม่สามารถเริ่มงานได้", false);
        }
      })
      .catch(function() {
        btn.disabled = false;
        showBanner("เกิดข้อผิดพลาดในการเชื่อมต่อ", false);
      });
    }
  </script>"""


def render_jobs_page(data: dict[str, Any]) -> str:
    stats = data["stats"]
    groups = data["groups"]
    pin_configured: bool = data["pin_configured"]
    queued_by_session: dict[str, list[dict[str, Any]]] = data["queued_by_session"]
    ledger_rows: list[dict[str, Any]] = data["ledger_rows"]
    latest_events: list[dict[str, Any]] = data["latest_events"]

    # Queued table
    queue_rows_html: list[str] = []
    if not queued_by_session:
        queue_rows_html.append('<tr><td colspan="4" class="empty-cell">ยังไม่มีรายการ</td></tr>')
    else:
        for session_name, items in queued_by_session.items():
            queue_rows_html.append(
                f'<tr class="group-row"><td colspan="4">Session: '
                f'<span class="session-pill">{esc(session_name)}</span> '
                f'<span class="muted">({len(items)} รายการ)</span></td></tr>'
            )
            for item in items:
                queue_rows_html.append(
                    "<tr>"
                    f'<td class="cell-title">{esc(item["title"])}</td>'
                    f'<td><span class="session-pill">{esc(item["session"])}</span></td>'
                    f'<td class="mono">{esc(item["queued_at"])}</td>'
                    f'<td class="mono">{esc(item["source_file"])}</td>'
                    "</tr>"
                )

    # History table
    history_rows_html: list[str] = []
    if not ledger_rows:
        history_rows_html.append('<tr><td colspan="4" class="empty-cell">ยังไม่มีรายการ</td></tr>')
    else:
        for row in ledger_rows:
            state_cell = render_badge(row["state"])
            if row["reason"]:
                state_cell += f' <span class="reason-text">{esc(row["reason"])}</span>'
            history_rows_html.append(
                "<tr>"
                f'<td class="cell-title">{esc(row["title"])}'
                f'<div class="sub-file">{esc(row["filename"])}</div></td>'
                f'<td><span class="session-pill">{esc(row["session"])}</span></td>'
                f"<td>{state_cell}</td>"
                f'<td class="mono">{esc(row["timestamp"] or "-")}</td>'
                "</tr>"
            )

    # Timeline
    events_html: list[str] = []
    if not latest_events:
        events_html.append('<li class="timeline-empty">ยังไม่มีรายการ</li>')
    else:
        for ev in latest_events:
            ev_type = str(ev.get("event") or ev.get("type") or "info")
            ev_time = str(ev.get("timestamp") or ev.get("date") or "-")
            if ev_type == "digest":
                ev_title = str(ev.get("text") or "สรุปประจำวัน").splitlines()[0]
            else:
                ev_title = str(ev.get("title") or ev.get("source_file") or "-")
            detail = ev.get("summary") or ev.get("reason")
            extra = f' <span class="reason-text">({esc(detail)})</span>' if detail else ""
            events_html.append(
                '<li class="timeline-item">'
                f'<span class="timeline-time mono">{esc(ev_time)}</span>'
                f'<span class="timeline-badge">{render_badge(ev_type)}</span>'
                f'<span class="timeline-title">{esc(ev_title)}{extra}</span>'
                "</li>"
            )

    # Combined active/queued content
    if groups["working"] and groups["queued"]:
        active_cards_html = render_job_cards(groups["working"], "working", pin_configured) + render_job_cards(
            groups["queued"], "queued", pin_configured
        )
    elif groups["working"]:
        active_cards_html = render_job_cards(groups["working"], "working", pin_configured)
    else:
        active_cards_html = render_job_cards(groups["queued"], "queued", pin_configured)

    # Rejected + failed content
    if groups["failed"] or groups["rejected"]:
        issues_html = (
            (render_job_cards(groups["failed"], "failed", pin_configured) if groups["failed"] else "")
            + (render_job_cards(groups["rejected"], "rejected", pin_configured) if groups["rejected"] else "")
        )
    else:
        issues_html = '<div class="empty-cell">ยังไม่มีรายการ</div>'

    body = f"""
    <div id="status-banner" role="alert"></div>

    <section class="stats-grid-6" aria-label="สรุปสถานะงาน">
      <div class="stat-card">
        <div class="stat-label">ฉบับร่าง (draft)</div>
        <div class="stat-value">{stats['draft']}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">รอในคิว (queued)</div>
        <div class="stat-value">{stats['queued_now']}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">กำลังทำ (working)</div>
        <div class="stat-value">{stats['working']}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">เสร็จสิ้น (done)</div>
        <div class="stat-value">{stats['done']}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">ถูกปฏิเสธ (rejected)</div>
        <div class="stat-value">{stats['rejected']}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">ล้มเหลว (failed)</div>
        <div class="stat-value">{stats['failed']}</div>
      </div>
    </section>

    <section class="card" id="drafts">
      <div class="card-header">
        <h2>งานฉบับร่าง (รอเริ่มงาน)</h2>
        <span class="count-pill">{len(groups['draft'])} รายการ</span>
      </div>
      {render_job_cards(groups['draft'], 'draft', pin_configured)}
    </section>

    <div class="two-col">
      <section class="card" id="status-queued">
        <div class="card-header">
          <h2>กำลังรอคิว / กำลังทำงาน</h2>
          <span class="count-pill">queued {len(groups['queued'])} · working {len(groups['working'])}</span>
        </div>
        {active_cards_html}
      </section>

      <section class="card" id="done">
        <div class="card-header">
          <h2>งานที่เสร็จสิ้นแล้ว (done)</h2>
          <span class="count-pill">{len(groups['done'])} รายการ</span>
        </div>
        {render_job_cards(groups['done'], 'done', pin_configured)}
      </section>
    </div>

    <section class="card" id="issues">
      <div class="card-header">
        <h2>งานที่ถูกปฏิเสธ / ล้มเหลว</h2>
        <span class="count-pill">rejected {len(groups['rejected'])} · failed {len(groups['failed'])}</span>
      </div>
      {issues_html}
    </section>

    <section class="card" id="queue">
      <div class="card-header">
        <h2>คิวงานปัจจุบัน</h2>
        <span class="muted">แยกตาม session</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ชื่องาน</th>
              <th>session</th>
              <th>เวลาที่เข้าคิว</th>
              <th>ชื่อไฟล์ต้นทาง</th>
            </tr>
          </thead>
          <tbody>{''.join(queue_rows_html)}</tbody>
        </table>
      </div>
    </section>

    <section class="card" id="history">
      <div class="card-header">
        <h2>ประวัติงาน</h2>
        <span class="muted">ledger: {stats['total_ledger']} · done dir: {data['done_count']} · rejected dir: {data['rejected_dir_count']}</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ชื่องาน</th>
              <th>session</th>
              <th>สถานะ</th>
              <th>เวลา</th>
            </tr>
          </thead>
          <tbody>{''.join(history_rows_html)}</tbody>
        </table>
      </div>
    </section>

    <section class="card" id="events">
      <div class="card-header">
        <h2>เหตุการณ์ล่าสุด</h2>
        <span class="muted">20 รายการล่าสุดจาก notify.jsonl</span>
      </div>
      <ul class="timeline">{''.join(events_html)}</ul>
    </section>
    """

    return render_app_shell(
        active_route="/",
        page_title="ศูนย์ควบคุมงาน",
        doc_title="AI-Bridge Console",
        section_kicker="หมวด: งาน (Jobs)",
        subtitle=f"อัปเดตล่าสุด: {data['updated_at']}",
        body_html=body,
        extra_script=ACTIVATE_SCRIPT,
    )


def render_unmeasurable_card(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    rows: list[str] = []
    for item in items:
        rows.append(
            "<tr>"
            f'<td class="cell-title">{esc(item.get("label") or "-")}</td>'
            f'<td><span class="badge badge-slate">{esc(item.get("value") or "วัดจากเครื่องนี้ไม่ได้")}</span></td>'
            f'<td class="muted">{esc(item.get("source") or "-")}</td>'
            "</tr>"
        )
    return (
        '<section class="card">'
        '<div class="card-header"><h2>รายการที่วัดจากเครื่องนี้ไม่ได้</h2>'
        '<span class="muted">แสดงอย่างโปร่งใส ไม่ประมาณค่าเอง</span></div>'
        '<div class="table-wrap"><table>'
        '<thead><tr><th>รายการ</th><th>สถานะ</th><th>เหตุผล / แหล่งข้อมูล</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div></section>"
    )


def render_quota_view(sec: dict[str, Any] | None, updated_at: str, is_stale: bool, stale_reason: str) -> str:
    title = "โควตาการใช้งานโมเดล AI"
    if is_stale or sec is None:
        body = (
            f'<div class="stale-banner">{esc(stale_reason)}'
            f'<div class="muted" style="margin-top:6px;">updated_at: {esc(updated_at)}</div></div>'
        )
    elif not sec.get("available"):
        err = sec.get("error") or "ไม่มีข้อมูลโควตาในขณะนี้"
        body = (
            '<section class="card"><div class="card-header"><h2>โควตาการใช้งานโมเดล AI</h2></div>'
            f'<div style="padding:20px;">ไม่สามารถดึงข้อมูลโควตาได้: <span class="mono">{esc(err)}</span></div></section>'
            + render_unmeasurable_card(sec.get("unmeasurable") or [])
        )
    else:
        cards_html: list[str] = []
        rows_html: list[str] = []
        for grp in sec.get("groups", []):
            gname = str(grp.get("name") or "-")
            for b in grp.get("buckets", []):
                pct = b.get("remaining_pct")
                pct_str = f"{pct:.1f}%" if isinstance(pct, (int, float)) else "วัดจากเครื่องนี้ไม่ได้"
                wlabel = str(b.get("window_label") or b.get("window") or "-")
                reset_at = str(b.get("reset_at") or "-")
                source = str(b.get("source") or sec.get("source") or "-")
                bar_w = max(0.0, min(100.0, float(pct))) if isinstance(pct, (int, float)) else 0.0

                cards_html.append(
                    '<div class="stat-card">'
                    f'<div class="stat-label">{esc(gname)} · {esc(wlabel)}</div>'
                    f'<div class="stat-value">{esc(pct_str)}</div>'
                    f'<div class="stat-sub">รีเซ็ต: {esc(reset_at)}</div>'
                    "</div>"
                )
                rows_html.append(
                    "<tr>"
                    f'<td class="cell-title">{esc(gname)}</td>'
                    f'<td><span class="badge badge-teal">{esc(wlabel)}</span></td>'
                    f'<td><span class="bar-track"><span class="bar-fill" style="width:{bar_w:.1f}%"></span></span>'
                    f'<strong class="mono">{esc(pct_str)}</strong></td>'
                    f'<td class="mono">{esc(reset_at)}</td>'
                    f'<td class="muted">{esc(source)}</td>'
                    "</tr>"
                )

        body = (
            f'<section class="stats-grid-4">{"".join(cards_html)}</section>'
            '<section class="card">'
            f'<div class="card-header"><h2>รายละเอียดโควตา (รอบ 5 ชั่วโมง และ รายสัปดาห์)</h2>'
            f'<span class="muted">updated_at: {esc(updated_at)}</span></div>'
            '<div class="table-wrap"><table>'
            '<thead><tr><th>กลุ่มโมเดล</th><th>ช่วงเวลา</th><th>คงเหลือ</th><th>เวลารีเซ็ต (Asia/Bangkok)</th><th>แหล่งข้อมูล</th></tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody>'
            "</table></div></section>"
            + render_unmeasurable_card(sec.get("unmeasurable") or [])
        )

    return render_app_shell(
        active_route="/quota",
        page_title=title,
        doc_title=f"{title} — AI-Bridge Console",
        section_kicker="หมวด: มอนิเตอร์ (Monitors)",
        subtitle=f"updated_at: {updated_at}",
        body_html=body,
    )


def render_vps_view(sec: dict[str, Any] | None, updated_at: str, is_stale: bool, stale_reason: str) -> str:
    title = "สถานะเซิร์ฟเวอร์ Oracle VPS"
    if is_stale or sec is None:
        body = (
            f'<div class="stale-banner">{esc(stale_reason)}'
            f'<div class="muted" style="margin-top:6px;">updated_at: {esc(updated_at)}</div></div>'
        )
    else:
        la = sec.get("loadavg") or {}
        mem = sec.get("memory") or {}
        disk = sec.get("disk") or {}
        up = sec.get("uptime") or {}
        caps = sec.get("caps") or {}
        cost = sec.get("oracle_cost") or {}

        load_str = f"{la.get('1m', '-')} / {la.get('5m', '-')} / {la.get('15m', '-')}" if "1m" in la else "วัดจากเครื่องนี้ไม่ได้"
        mem_str = f"{mem.get('used_gb', '-')} / {mem.get('total_gb', '-')} GiB" if "used_gb" in mem else "วัดจากเครื่องนี้ไม่ได้"
        mem_pct = f"{mem.get('used_pct')}%" if mem.get("used_pct") is not None else "-"
        disk_str = f"{disk.get('used_gb', '-')} / {disk.get('total_gb', '-')} GiB" if "used_gb" in disk else "วัดจากเครื่องนี้ไม่ได้"
        disk_pct = f"{disk.get('used_pct')}%" if disk.get("used_pct") is not None else "-"
        up_str = str(up.get("text") or "วัดจากเครื่องนี้ไม่ได้")

        cost_rows: list[str] = []
        if cost.get("available"):
            cur = str(cost.get("currency") or "SGD")
            est_tag = ' <span class="badge badge-amber">estimate</span>' if cost.get("is_estimate") else ""
            cost_rows.append(
                "<tr>"
                '<td class="cell-title">ค่าใช้จ่ายสะสมช่วงทดลอง (OCI)</td>'
                f'<td class="mono">{esc(cost.get("total_cost"))} {esc(cur)}</td>'
                f'<td class="muted">ข้อมูลถึง {esc(cost.get("through_date_utc"))} (รายงานเมื่อ {esc(cost.get("generated_at"))})</td>'
                f'<td class="muted">{esc(cost.get("source"))}</td>'
                "</tr>"
            )
            cost_rows.append(
                "<tr>"
                f'<td class="cell-title">เครดิตคงเหลือโดยประมาณ{est_tag}</td>'
                f'<td class="mono">{esc(cost.get("estimated_remaining_credit"))} {esc(cur)}</td>'
                f'<td class="muted">ช่วงทดลอง {esc(cost.get("trial_start"))} ถึง {esc(cost.get("trial_end"))}</td>'
                f'<td class="muted">{esc(cost.get("source"))}</td>'
                "</tr>"
            )
        else:
            cost_rows.append(
                "<tr>"
                '<td class="cell-title">ค่าใช้จ่าย OCI (oracle-monitor)</td>'
                '<td><span class="badge badge-slate">วัดจากเครื่องนี้ไม่ได้</span></td>'
                f'<td class="muted">{esc(cost.get("error") or "ไม่พบ report.json")}</td>'
                f'<td class="muted">{esc(cost.get("source") or "-")}</td>'
                "</tr>"
            )

        body = (
            '<section class="stats-grid-4">'
            f'<div class="stat-card"><div class="stat-label">Load Average (1/5/15m)</div><div class="stat-value" style="font-size:21px;">{esc(load_str)}</div>'
            f'<div class="stat-sub">OCPU: {esc(la.get("ocpu_count", "-"))} / cap {esc(caps.get("ocpu", 4))}</div></div>'
            f'<div class="stat-card"><div class="stat-label">หน่วยความจำ (RAM)</div><div class="stat-value" style="font-size:24px;">{esc(mem_pct)}</div>'
            f'<div class="stat-sub">{esc(mem_str)} · cap {esc(caps.get("ram_gb", 24))} GB</div></div>'
            f'<div class="stat-card"><div class="stat-label">พื้นที่ดิสก์ (/)</div><div class="stat-value" style="font-size:24px;">{esc(disk_pct)}</div>'
            f'<div class="stat-sub">{esc(disk_str)} · cap {esc(caps.get("storage_gb", 200))} GB</div></div>'
            f'<div class="stat-card"><div class="stat-label">Uptime</div><div class="stat-value" style="font-size:20px;">{esc(up_str)}</div>'
            f'<div class="stat-sub">Guardrail: {esc(caps.get("instances", 1))} × {esc(caps.get("shape", "A1.Flex"))}</div></div>'
            "</section>"
            '<section class="card">'
            f'<div class="card-header"><h2>ทรัพยากรเครื่องและเพดานอ้างอิง (Guardrail Caps)</h2>'
            f'<span class="muted">updated_at: {esc(updated_at)}</span></div>'
            '<div class="table-wrap"><table>'
            '<thead><tr><th>รายการ</th><th>ค่าที่วัดได้</th><th>เพดานอ้างอิง</th><th>แหล่งข้อมูล</th></tr></thead>'
            "<tbody>"
            f'<tr><td class="cell-title">CPU / Load</td><td class="mono">{esc(load_str)} ({esc(la.get("ocpu_count", "-"))} OCPU)</td><td>{esc(caps.get("ocpu", 4))} OCPU ({esc(caps.get("instances", 1))} A1.Flex)</td><td class="muted">{esc(la.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">RAM</td><td class="mono">{esc(mem_str)} ({esc(mem_pct)})</td><td>{esc(caps.get("ram_gb", 24))} GB</td><td class="muted">{esc(mem.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">Storage (/)</td><td class="mono">{esc(disk_str)} ({esc(disk_pct)})</td><td>{esc(caps.get("storage_gb", 200))} GB</td><td class="muted">{esc(disk.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">Uptime</td><td class="mono">{esc(up_str)}</td><td>-</td><td class="muted">{esc(up.get("source") or "-")}</td></tr>'
            "</tbody></table></div></section>"
            '<section class="card">'
            '<div class="card-header"><h2>สรุปค่าใช้จ่าย Oracle Cloud (oracle-monitor)</h2>'
            '<span class="muted">อัปเดตวันละครั้ง 07:30</span></div>'
            '<div class="table-wrap"><table>'
            '<thead><tr><th>รายการ</th><th>ค่า</th><th>หมายเหตุ</th><th>แหล่งข้อมูล</th></tr></thead>'
            f'<tbody>{"".join(cost_rows)}</tbody>'
            "</table></div></section>"
            + render_unmeasurable_card(sec.get("unmeasurable") or [])
        )

    return render_app_shell(
        active_route="/vps",
        page_title=title,
        doc_title=f"{title} — AI-Bridge Console",
        section_kicker="หมวด: มอนิเตอร์ (Monitors)",
        subtitle=f"updated_at: {updated_at}",
        body_html=body,
    )


def render_webool_view(sec: dict[str, Any] | None, updated_at: str, is_stale: bool, stale_reason: str) -> str:
    title = "สถานะระบบ Webool"
    if is_stale or sec is None:
        body = (
            f'<div class="stale-banner">{esc(stale_reason)}'
            f'<div class="muted" style="margin-top:6px;">updated_at: {esc(updated_at)}</div></div>'
        )
    else:
        prod = sec.get("production") or {}
        stage = sec.get("staging") or {}
        rel = sec.get("staging_release") or {}
        git = sec.get("git") or {}

        def probe_badge(p: dict[str, Any]) -> str:
            if p.get("ok"):
                return f'<span class="badge badge-green">HTTP {esc(p.get("status_code"))}</span>'
            if p.get("status_code") is not None:
                return f'<span class="badge badge-red">HTTP {esc(p.get("status_code"))}</span>'
            return '<span class="badge badge-red">UNREACHABLE</span>'

        prod_lat = f"{prod.get('latency_ms')} ms" if prod.get("latency_ms") is not None else "-"
        stage_lat = f"{stage.get('latency_ms')} ms" if stage.get("latency_ms") is not None else "-"
        git_tree = str(git.get("working_tree") or "-")
        git_badge = (
            '<span class="badge badge-green">clean</span>'
            if git_tree == "clean"
            else f'<span class="badge badge-amber">{esc(git_tree)}</span>'
        )

        body = (
            '<section class="stats-grid-4">'
            f'<div class="stat-card"><div class="stat-label">Production Health</div><div class="stat-value" style="font-size:22px;">{probe_badge(prod)}</div>'
            f'<div class="stat-sub">Latency: {esc(prod_lat)}</div></div>'
            f'<div class="stat-card"><div class="stat-label">Staging Health (8001)</div><div class="stat-value" style="font-size:22px;">{probe_badge(stage)}</div>'
            f'<div class="stat-sub">Latency: {esc(stage_lat)}</div></div>'
            f'<div class="stat-card"><div class="stat-label">Git Branch / Commit</div><div class="stat-value" style="font-size:20px;">{esc(git.get("branch", "-"))} @ {esc(git.get("commit", "-"))}</div>'
            f'<div class="stat-sub">Working tree: {git_badge}</div></div>'
            f'<div class="stat-card"><div class="stat-label">Staging Release</div><div class="stat-value" style="font-size:18px;">{esc(rel.get("release", "-"))}</div>'
            f'<div class="stat-sub">current symlink</div></div>'
            "</section>"
            '<section class="card">'
            f'<div class="card-header"><h2>สถานะ Endpoint และซอร์สโค้ด (อ่านเฉพาะ metadata)</h2>'
            f'<span class="muted">updated_at: {esc(updated_at)}</span></div>'
            '<div class="table-wrap"><table>'
            '<thead><tr><th>รายการ</th><th>สถานะ / ค่า</th><th>รายละเอียด</th><th>แหล่งข้อมูล</th></tr></thead>'
            "<tbody>"
            f'<tr><td class="cell-title">Production</td><td>{probe_badge(prod)}</td><td class="mono">{esc(prod_lat)}</td><td class="muted">{esc(prod.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">Staging (port 8001)</td><td>{probe_badge(stage)}</td><td class="mono">{esc(stage_lat)}</td><td class="muted">{esc(stage.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">Staging Release</td><td class="mono">{esc(rel.get("release") or "-")}</td><td>active release directory</td><td class="muted">{esc(rel.get("source") or "-")}</td></tr>'
            f'<tr><td class="cell-title">Git Clone</td><td class="mono">{esc(git.get("branch", "-"))} ({esc(git.get("commit", "-"))}) {git_badge}</td><td class="mono">last commit: {esc(git.get("commit_time", "-"))}</td><td class="muted">{esc(git.get("source") or "-")}</td></tr>'
            "</tbody></table></div></section>"
            + render_unmeasurable_card(sec.get("unmeasurable") or [])
        )

    return render_app_shell(
        active_route="/webool",
        page_title=title,
        doc_title=f"{title} — AI-Bridge Console",
        section_kicker="หมวด: มอนิเตอร์ (Monitors)",
        subtitle=f"updated_at: {updated_at}",
        body_html=body,
    )
