/**
 * MuseActivityPanel - Read-only UI panel displaying recent scheduled runs and market-check activity.
 * Enhanced for Pilot 2 with row selection callbacks and custom DOM event dispatch.
 * Pure vanilla JavaScript (ES6+), zero external runtime dependencies.
 */
class MuseActivityPanel {
  /**
   * @param {string|HTMLElement} containerId - The DOM element or ID to mount to.
   * @param {Object} [options={}] - Configuration options.
   * @param {string} [options.apiUrl='/api/v1/muse/runs'] - Endpoint for Muse run records.
   * @param {number} [options.limit=10] - Number of run records to retrieve (1-50).
   * @param {boolean} [options.autoFetch=true] - Whether to fetch automatically upon render.
   * @param {Function} [options.onSelectRun=null] - Callback invoked when a run row is selected: (runId) => void.
   */
  constructor(containerId, options = {}) {
    if (typeof containerId === 'string') {
      this.containerId = containerId.replace(/^#/, '');
      this.container = null;
    } else if (containerId && containerId.nodeType) {
      this.container = containerId;
      this.containerId = containerId.id || 'muse-activity-container';
    } else {
      this.containerId = 'muse-activity-container';
      this.container = null;
    }

    this.options = {
      apiUrl: '/api/v1/muse/runs',
      limit: 10,
      autoFetch: true,
      onSelectRun: null,
      ...options,
    };

    this.currentStatusFilter = null;
    this.init();
  }

  /**
   * Initializes and mounts the component.
   */
  init() {
    this.render();
    if (this.options.autoFetch) {
      this.fetchRuns();
    }
  }

  /**
   * Renders the shell structure and styles into the container.
   */
  render() {
    if (!this.container) {
      this.container = document.getElementById(this.containerId);
    }
    if (!this.container) {
      console.error(`[MuseActivityPanel] Container element #${this.containerId} not found.`);
      return;
    }

    this.container.innerHTML = `
      <div class="muse-activity-panel" style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #1e293b; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.05);">
        <header style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; border-bottom: 1px solid #f1f5f9; padding-bottom: 12px;">
          <div>
            <div style="display: flex; align-items: center; gap: 8px;">
              <h3 style="margin: 0; font-size: 1.125rem; font-weight: 600; color: #0f172a;">Meta Muse Activity</h3>
              <span style="font-size: 0.65rem; font-weight: 700; text-transform: uppercase; background: #fef3c7; color: #92400e; padding: 2px 6px; border-radius: 4px; border: 1px solid #fde68a;">Synthetic Mock</span>
            </div>
            <p style="margin: 4px 0 0; font-size: 0.8125rem; color: #64748b;">Recent scheduled runs & market-check activity (Click any row for run details)</p>
          </div>
          <div class="muse-controls" style="display: flex; gap: 8px; align-items: center;">
            <select class="muse-filter-status" style="font-size: 0.8125rem; padding: 4px 8px; border-radius: 4px; border: 1px solid #cbd5e1; background: #fff; color: #334155; cursor: pointer;">
              <option value="">All Statuses</option>
              <option value="completed">Completed</option>
              <option value="running">Running</option>
              <option value="failed">Failed</option>
            </select>
            <button class="muse-refresh-btn" type="button" style="font-size: 0.8125rem; padding: 5px 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; cursor: pointer; color: #334155; font-weight: 500;">
              Refresh
            </button>
          </div>
        </header>
        <div class="muse-content-body" aria-live="polite"></div>
      </div>
    `;

    // Event listeners
    const filterSelect = this.container.querySelector('.muse-filter-status');
    filterSelect.addEventListener('change', (e) => {
      this.currentStatusFilter = e.target.value || null;
      this.fetchRuns(this.currentStatusFilter);
    });

    const refreshBtn = this.container.querySelector('.muse-refresh-btn');
    refreshBtn.addEventListener('click', () => {
      this.fetchRuns(this.currentStatusFilter);
    });
  }

  /**
   * Fetches run data from the API endpoint.
   * @param {string|null} [statusFilter=null] - Filter by 'completed', 'running', or 'failed'.
   */
  async fetchRuns(statusFilter = null) {
    this.currentStatusFilter = statusFilter;
    this.showLoading();

    try {
      const url = new URL(this.options.apiUrl, window.location.origin);
      url.searchParams.set('limit', this.options.limit);
      if (statusFilter) {
        url.searchParams.set('status', statusFilter);
      }

      const response = await fetch(url.toString(), {
        headers: { Accept: 'application/json' },
      });

      if (!response.ok) {
        let errorDetail = `Request failed with status ${response.status}`;
        try {
          const errData = await response.json();
          if (errData.detail) {
            errorDetail = typeof errData.detail === 'string'
              ? errData.detail
              : JSON.stringify(errData.detail);
          }
        } catch (_) {}
        throw new Error(errorDetail);
      }

      const data = await response.json();
      const runs = data.runs || [];
      const total = typeof data.total === 'number' ? data.total : runs.length;

      if (runs.length === 0) {
        this.showEmpty('No recent Muse runs found');
      } else {
        this.showSuccess(runs, total);
      }
    } catch (err) {
      this.showError(err.message || 'Failed to retrieve run activity records');
    }
  }

  /**
   * Renders the loading skeleton / spinner state.
   */
  showLoading() {
    const body = this.getBodyElement();
    if (!body) return;

    body.innerHTML = `
      <div style="display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 40px 16px; color: #64748b;">
        <div class="muse-spinner" style="width: 28px; height: 28px; border: 3px solid #e2e8f0; border-top-color: #3b82f6; border-radius: 50%; animation: muse-spin 0.8s linear infinite; margin-bottom: 12px;"></div>
        <div style="font-size: 0.875rem;">Loading activity runs...</div>
      </div>
      <style>
        @keyframes muse-spin {
          to { transform: rotate(360deg); }
        }
      </style>
    `;
  }

  /**
   * Renders the empty state.
   * @param {string} [message="No recent Muse runs found"]
   */
  showEmpty(message = 'No recent Muse runs found') {
    const body = this.getBodyElement();
    if (!body) return;

    body.innerHTML = `
      <div style="text-align: center; padding: 36px 16px; color: #64748b; background: #f8fafc; border-radius: 6px; border: 1px dashed #cbd5e1;">
        <svg style="width: 32px; height: 32px; margin: 0 auto 8px; color: #94a3b8; display: block;" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
        </svg>
        <div style="font-size: 0.875rem; font-weight: 500; color: #475569;">${this.escapeHtml(message)}</div>
      </div>
    `;
  }

  /**
   * Renders an error banner with a Retry button.
   * @param {string} errorMessage - Error description.
   */
  showError(errorMessage) {
    const body = this.getBodyElement();
    if (!body) return;

    body.innerHTML = `
      <div style="padding: 16px; border-radius: 6px; background-color: #fef2f2; border: 1px solid #fecaca; color: #991b1b; display: flex; justify-content: space-between; align-items: center; gap: 12px;">
        <div style="display: flex; align-items: flex-start; gap: 10px;">
          <svg style="width: 20px; height: 20px; flex-shrink: 0; margin-top: 1px; color: #dc2626;" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <div>
            <div style="font-weight: 600; font-size: 0.875rem;">Error loading run activity</div>
            <div style="font-size: 0.8125rem; margin-top: 2px; color: #b91c1c;">${this.escapeHtml(errorMessage)}</div>
          </div>
        </div>
        <button class="muse-retry-btn" type="button" style="flex-shrink: 0; background: #dc2626; color: #ffffff; border: none; padding: 6px 12px; font-size: 0.8125rem; border-radius: 4px; font-weight: 500; cursor: pointer;">
          Retry
        </button>
      </div>
    `;

    const retryBtn = body.querySelector('.muse-retry-btn');
    if (retryBtn) {
      retryBtn.addEventListener('click', () => this.fetchRuns(this.currentStatusFilter));
    }
  }

  /**
   * Renders the runs list in a formatted table with row-click selection.
   * @param {Array<Object>} runs - List of run records.
   * @param {number} total - Total records count.
   */
  showSuccess(runs, total) {
    const body = this.getBodyElement();
    if (!body) return;

    const rowsHtml = runs
      .map((run) => {
        const formattedDate = this.formatUtcDate(run.timestamp);
        const statusBadge = this.renderStatusBadge(run.status);
        const duration = typeof run.duration_seconds === 'number' ? `${run.duration_seconds.toFixed(1)}s` : '—';
        const actions = typeof run.actions_taken === 'number' ? run.actions_taken : '0';
        const portfolio = run.portfolio ? `<code style="font-size: 0.75rem; background: #f1f5f9; padding: 2px 5px; border-radius: 4px; color: #475569;">${this.escapeHtml(run.portfolio)}</code>` : '—';

        return `
          <tr class="muse-run-row" data-run-id="${this.escapeHtml(run.run_id)}" style="border-bottom: 1px solid #f1f5f9; cursor: pointer; transition: background-color 0.15s ease;" onmouseover="this.style.backgroundColor='#f8fafc'" onmouseout="this.style.backgroundColor='transparent'">
            <td style="padding: 10px 8px; font-size: 0.8125rem; font-family: monospace; color: #2563eb; font-weight: 600; white-space: nowrap;">
              ${this.escapeHtml(run.run_id || '—')} ↗
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem; color: #475569; white-space: nowrap;">
              ${formattedDate}
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem; white-space: nowrap;">
              ${statusBadge}
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem;">
              ${portfolio}
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem; text-align: center; color: #1e293b; font-weight: 500;">
              ${actions}
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem; color: #64748b; white-space: nowrap;">
              ${duration}
            </td>
            <td style="padding: 10px 8px; font-size: 0.8125rem; color: #334155; min-width: 220px;">
              ${this.escapeHtml(run.summary || '—')}
            </td>
          </tr>
        `;
      })
      .join('');

    body.innerHTML = `
      <div style="overflow-x: auto;">
        <table style="width: 100%; border-collapse: collapse; text-align: left;">
          <thead>
            <tr style="border-bottom: 2px solid #e2e8f0; font-size: 0.75rem; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em;">
              <th style="padding: 8px;">Run ID</th>
              <th style="padding: 8px;">Timestamp (UTC)</th>
              <th style="padding: 8px;">Status</th>
              <th style="padding: 8px;">Portfolio</th>
              <th style="padding: 8px; text-align: center;">Actions</th>
              <th style="padding: 8px;">Duration</th>
              <th style="padding: 8px;">Summary</th>
            </tr>
          </thead>
          <tbody>
            ${rowsHtml}
          </tbody>
        </table>
      </div>
      <div style="margin-top: 12px; font-size: 0.75rem; color: #94a3b8; display: flex; justify-content: space-between; align-items: center;">
        <span>Tip: Click any row to view execution detail & signal drawer</span>
        <span>Showing ${runs.length} of ${total} record${total === 1 ? '' : 's'}</span>
      </div>
    `;

    // Row selection handler
    const tbody = body.querySelector('tbody');
    if (tbody) {
      tbody.addEventListener('click', (e) => {
        const row = e.target.closest('tr.muse-run-row');
        if (!row) return;
        const runId = row.getAttribute('data-run-id');
        if (!runId) return;

        if (typeof this.options.onSelectRun === 'function') {
          this.options.onSelectRun(runId);
        }

        const event = new CustomEvent('muse:select-run', {
          detail: { runId },
          bubbles: true,
        });
        this.container.dispatchEvent(event);
      });
    }
  }

  /**
   * Helper to simulate UI states for testing and previewing without a live backend.
   * @param {'loading'|'empty'|'success'|'error'} stateName
   */
  simulateState(stateName) {
    switch (stateName.toLowerCase()) {
      case 'loading':
        this.showLoading();
        break;
      case 'empty':
        this.showEmpty('No recent Muse runs found');
        break;
      case 'error':
        this.showError('Simulated error: Failed to retrieve run activity records');
        break;
      case 'success':
      default:
        this.showSuccess(
          [
            {
              run_id: 'run-20261102-090000',
              timestamp: '2026-11-02T09:00:00Z',
              agent: 'Meta Muse (Synthetic)',
              portfolio: 'paper_momentum',
              status: 'completed',
              duration_seconds: 12.4,
              actions_taken: 2,
              summary: 'Market check completed. Scanned 15 tickers, 2 signals generated.',
            },
            {
              run_id: 'run-20261102-083000',
              timestamp: '2026-11-02T08:30:00Z',
              agent: 'Meta Muse (Synthetic)',
              portfolio: 'paper_momentum',
              status: 'completed',
              duration_seconds: 9.1,
              actions_taken: 0,
              summary: 'Market check completed. Scanned 15 tickers, no trade triggers.',
            },
            {
              run_id: 'run-20261102-080000',
              timestamp: '2026-11-02T08:00:00Z',
              agent: 'Meta Muse (Synthetic)',
              portfolio: 'paper_news',
              status: 'failed',
              duration_seconds: 2.3,
              actions_taken: 0,
              summary: 'Network timeout during sentiment parsing feed.',
            },
          ],
          3
        );
        break;
    }
  }

  /**
   * Helper to get the inner content body element.
   * @private
   */
  getBodyElement() {
    if (!this.container) {
      this.container = document.getElementById(this.containerId);
    }
    return this.container ? this.container.querySelector('.muse-content-body') : null;
  }

  /**
   * Formats ISO 8601 string to a readable UTC date/time string.
   * @private
   */
  formatUtcDate(isoString) {
    if (!isoString) return '—';
    try {
      const date = new Date(isoString);
      if (isNaN(date.getTime())) return isoString;
      return date.toISOString().replace('T', ' ').substring(0, 19) + ' UTC';
    } catch (_) {
      return isoString;
    }
  }

  /**
   * Returns an HTML string for the status badge.
   * @private
   */
  renderStatusBadge(status) {
    const normalized = (status || '').toLowerCase();
    let bg = '#f1f5f9';
    let text = '#475569';
    let border = '#cbd5e1';

    if (normalized === 'completed') {
      bg = '#ecfdf5';
      text = '#047857';
      border = '#a7f3d0';
    } else if (normalized === 'running') {
      bg = '#eff6ff';
      text = '#1d4ed8';
      border = '#bfdbfe';
    } else if (normalized === 'failed') {
      bg = '#fef2f2';
      text = '#b91c1c';
      border = '#fecaca';
    }

    return `
      <span style="display: inline-block; font-size: 0.6875rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.025em; padding: 2px 7px; border-radius: 9999px; background: ${bg}; color: ${text}; border: 1px solid ${border};">
        ${this.escapeHtml(status || 'unknown')}
      </span>
    `;
  }

  /**
   * Sanitizes strings for safe DOM insertion to neutralize XSS.
   * @private
   */
  escapeHtml(str) {
    if (typeof str !== 'string') return String(str ?? '');
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { MuseActivityPanel };
} else if (typeof window !== 'undefined') {
  window.MuseActivityPanel = MuseActivityPanel;
}
