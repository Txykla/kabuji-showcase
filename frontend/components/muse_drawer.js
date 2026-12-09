/**
 * MuseRunDrawer - Slide-out drawer component for inspecting detailed Muse run execution phases,
 * trade signals, and diagnostic logs.
 * Pure vanilla JavaScript (ES6+), zero external runtime dependencies.
 */
class MuseRunDrawer {
  /**
   * @param {string|HTMLElement} containerId - Container DOM element or ID to mount the drawer.
   * @param {Object} [options={}] - Configuration options.
   * @param {string} [options.apiUrl='/api/v1/muse/runs'] - Base endpoint for Muse run records.
   * @param {Function} [options.onClose=null] - Optional callback when drawer closes.
   */
  constructor(containerId = 'muse-drawer-root', options = {}) {
    if (typeof containerId === 'string') {
      this.containerId = containerId.replace(/^#/, '');
      this.container = null;
    } else if (containerId && containerId.nodeType) {
      this.container = containerId;
      this.containerId = containerId.id || 'muse-drawer-root';
    } else {
      this.containerId = 'muse-drawer-root';
      this.container = null;
    }

    this.options = {
      apiUrl: '/api/v1/muse/runs',
      onClose: null,
      ...options,
    };

    this.currentRunId = null;
    this.currentAbortController = null;
    this.isOpen = false;

    this.init();
  }

  /**
   * Initializes DOM elements and event bindings.
   */
  init() {
    this.ensureContainer();
    this.renderShell();
  }

  /**
   * Ensures the mount container exists in DOM.
   * @private
   */
  ensureContainer() {
    if (!this.container) {
      this.container = document.getElementById(this.containerId);
    }
    if (!this.container) {
      this.container = document.createElement('div');
      this.container.id = this.containerId;
      document.body.appendChild(this.container);
    }
  }

  /**
   * Renders the drawer panel and backdrop overlay.
   * @private
   */
  renderShell() {
    this.container.innerHTML = `
      <div class="muse-drawer-overlay"></div>
      <aside class="muse-drawer-panel" role="dialog" aria-modal="true" aria-label="Muse Run Details">
        <header class="muse-drawer-header">
          <div>
            <div style="display: flex; align-items: center; gap: 8px;">
              <span class="muse-drawer-run-id" style="font-family: monospace; font-size: 1rem; font-weight: 700; color: #0f172a;">Run Details</span>
              <span class="muse-synthetic-badge">Synthetic Mock</span>
            </div>
            <div class="muse-drawer-subhead" style="font-size: 0.75rem; color: #64748b; margin-top: 2px;">Execution detail & diagnostic signals</div>
          </div>
          <button class="muse-drawer-close-btn" type="button" aria-label="Close drawer">&times;</button>
        </header>
        <div class="muse-drawer-content" aria-live="polite"></div>
      </aside>
    `;

    this.overlayEl = this.container.querySelector('.muse-drawer-overlay');
    this.panelEl = this.container.querySelector('.muse-drawer-panel');
    this.contentEl = this.container.querySelector('.muse-drawer-content');
    this.runIdEl = this.container.querySelector('.muse-drawer-run-id');

    const closeBtn = this.container.querySelector('.muse-drawer-close-btn');
    closeBtn.addEventListener('click', () => this.close());
    this.overlayEl.addEventListener('click', () => this.close());

    // Close on Escape key
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.isOpen) {
        this.close();
      }
    });
  }

  /**
   * Opens the drawer and fetches details for the specified run ID.
   * Cancels any in-flight fetch on rapid switching.
   * @param {string} runId
   */
  async open(runId) {
    if (!runId) return;

    // Abort previous in-flight requests
    if (this.currentAbortController) {
      this.currentAbortController.abort();
    }
    this.currentAbortController = new AbortController();
    const signal = this.currentAbortController.signal;

    this.currentRunId = runId;
    this.isOpen = true;

    if (this.runIdEl) {
      this.runIdEl.textContent = runId;
    }

    this.panelEl.classList.add('active');
    this.overlayEl.classList.add('active');
    this.showLoading();

    try {
      const base = this.options.apiUrl.replace(/\/+$/, '');
      const detailUrl = `${base}/${encodeURIComponent(runId)}`;
      const logsUrl = `${base}/${encodeURIComponent(runId)}/logs`;

      // Parallel fetch with AbortSignal
      const [detailRes, logsRes] = await Promise.allSettled([
        fetch(detailUrl, { signal, headers: { Accept: 'application/json' } }),
        fetch(logsUrl, { signal, headers: { Accept: 'application/json' } }),
      ]);

      if (signal.aborted) return;

      // Handle detail response
      if (detailRes.status === 'rejected') {
        if (detailRes.reason && detailRes.reason.name === 'AbortError') return;
        throw new Error(detailRes.reason ? detailRes.reason.message : 'Failed to fetch run details');
      }

      const res = detailRes.value;
      if (!res.ok) {
        if (res.status === 404) {
          this.showNotFound(runId);
          return;
        }
        let errMessage = `Error ${res.status}`;
        try {
          const errData = await res.json();
          if (errData.detail) errMessage = typeof errData.detail === 'string' ? errData.detail : JSON.stringify(errData.detail);
        } catch (_) {}
        throw new Error(errMessage);
      }

      const detailData = await res.json();

      // Handle logs response (resilient partial failure)
      let logsData = [];
      let logError = null;
      if (logsRes.status === 'fulfilled' && logsRes.value.ok) {
        try {
          const parsedLogs = await logsRes.value.json();
          logsData = parsedLogs.logs || [];
        } catch (_) {
          logError = 'Failed to parse execution log stream';
        }
      } else {
        logError = 'Logs endpoint unavailable for this run';
      }

      this.showSuccess(detailData, logsData, logError);
    } catch (err) {
      if (signal.aborted || (err && err.name === 'AbortError')) return;
      this.showError(err.message || 'Failed to load execution details');
    }
  }

  /**
   * Closes the drawer panel and resets state.
   */
  close() {
    if (this.currentAbortController) {
      this.currentAbortController.abort();
      this.currentAbortController = null;
    }
    this.isOpen = false;
    if (this.panelEl) this.panelEl.classList.remove('active');
    if (this.overlayEl) this.overlayEl.classList.remove('active');

    if (typeof this.options.onClose === 'function') {
      this.options.onClose();
    }
  }

  /**
   * Renders the loading skeleton.
   */
  showLoading() {
    if (!this.contentEl) return;
    this.contentEl.innerHTML = `
      <div style="padding: 40px 16px; text-align: center; color: #64748b;">
        <div style="width: 32px; height: 32px; border: 3px solid #e2e8f0; border-top-color: #3b82f6; border-radius: 50%; animation: muse-spin 0.8s linear infinite; margin: 0 auto 16px;"></div>
        <div style="font-size: 0.875rem; font-weight: 500;">Loading run execution details...</div>
      </div>
      <style>@keyframes muse-spin { to { transform: rotate(360deg); } }</style>
    `;
  }

  /**
   * Renders 404 Not Found state.
   * @param {string} runId
   */
  showNotFound(runId) {
    if (!this.contentEl) return;
    this.contentEl.innerHTML = `
      <div style="padding: 24px; border-radius: 8px; background: #fff1f2; border: 1px solid #fecdd3; color: #9f1239; margin-top: 16px;">
        <div style="font-size: 1rem; font-weight: 700; margin-bottom: 6px;">Run Not Found (404)</div>
        <div style="font-size: 0.8125rem; line-height: 1.5; color: #be123c;">
          Run identifier <code style="font-family: monospace; background: #ffe4e6; padding: 2px 6px; border-radius: 4px;">${this.escapeHtml(runId)}</code> was not found in the synthetic record store.
        </div>
        <button class="muse-drawer-back-btn" type="button" style="margin-top: 16px; background: #be123c; color: #ffffff; border: none; padding: 8px 14px; border-radius: 4px; font-size: 0.8125rem; font-weight: 600; cursor: pointer;">
          Back to list
        </button>
      </div>
    `;

    const backBtn = this.contentEl.querySelector('.muse-drawer-back-btn');
    if (backBtn) {
      backBtn.addEventListener('click', () => this.close());
    }
  }

  /**
   * Renders error state.
   * @param {string} message
   */
  showError(message) {
    if (!this.contentEl) return;
    this.contentEl.innerHTML = `
      <div style="padding: 20px; border-radius: 8px; background: #fef2f2; border: 1px solid #fecaca; color: #991b1b;">
        <div style="font-weight: 600; font-size: 0.9375rem; margin-bottom: 4px;">Error Loading Details</div>
        <div style="font-size: 0.8125rem; color: #b91c1c;">${this.escapeHtml(message)}</div>
        <button class="muse-drawer-retry-btn" type="button" style="margin-top: 14px; background: #dc2626; color: #fff; border: none; padding: 6px 12px; border-radius: 4px; font-size: 0.8125rem; cursor: pointer;">
          Retry
        </button>
      </div>
    `;

    const retryBtn = this.contentEl.querySelector('.muse-drawer-retry-btn');
    if (retryBtn) {
      retryBtn.addEventListener('click', () => this.open(this.currentRunId));
    }
  }

  /**
   * Renders the complete run execution detail view.
   * @param {Object} detail - Run detail object.
   * @param {Array<Object>} logs - Log stream entries.
   * @param {string|null} logError - Optional partial log failure notice.
   */
  showSuccess(detail, logs = [], logError = null) {
    if (!this.contentEl) return;

    const isFailed = (detail.status || '').toLowerCase() === 'failed';
    const statusBg = isFailed ? '#fef2f2' : '#ecfdf5';
    const statusText = isFailed ? '#b91c1c' : '#047857';
    const statusBorder = isFailed ? '#fecaca' : '#a7f3d0';

    // Failure diagnostic banner
    let failureBannerHtml = '';
    if (isFailed && detail.failure_reason) {
      failureBannerHtml = `
        <div style="padding: 12px 14px; border-radius: 6px; background: #fff1f2; border: 1px solid #fda4af; color: #9f1239; margin-bottom: 16px; font-size: 0.8125rem;">
          <div style="font-weight: 700; margin-bottom: 2px;">Execution Aborted</div>
          <div>${this.escapeHtml(detail.failure_reason)}</div>
        </div>
      `;
    }

    // Phases list
    const phases = detail.phases || [];
    const phasesHtml = phases.length === 0
      ? '<div style="font-size: 0.8125rem; color: #94a3b8; font-style: italic;">No execution phases recorded.</div>'
      : phases.map((phase, idx) => {
          const pStatus = (phase.status || '').toLowerCase();
          const pCompleted = pStatus === 'completed';
          return `
            <div class="muse-phase-card ${pCompleted ? 'completed' : 'failed'}">
              <span style="font-size: 0.75rem; font-weight: 700; color: #64748b; min-width: 18px;">${idx + 1}.</span>
              <div style="flex: 1;">
                <div style="display: flex; justify-content: space-between; align-items: center;">
                  <span style="font-size: 0.8125rem; font-weight: 600; color: #1e293b; text-transform: capitalize;">${this.escapeHtml((phase.phase_name || '').replace(/_/g, ' '))}</span>
                  <span style="font-size: 0.75rem; color: #64748b;">${typeof phase.duration_seconds === 'number' ? phase.duration_seconds.toFixed(1) + 's' : ''}</span>
                </div>
                <div style="font-size: 0.75rem; color: #475569; margin-top: 2px;">${this.escapeHtml(phase.details || '')}</div>
              </div>
            </div>
          `;
        }).join('');

    // Signals list
    const signals = detail.signals || [];
    const signalsHtml = signals.length === 0
      ? '<div style="font-size: 0.8125rem; color: #94a3b8; font-style: italic;">No trade signals generated during this run.</div>'
      : signals.map((sig) => {
          const isBuy = (sig.action || '').toUpperCase() === 'BUY';
          const badgeBg = isBuy ? '#eff6ff' : '#fef2f2';
          const badgeColor = isBuy ? '#1d4ed8' : '#b91c1c';
          return `
            <div class="muse-signal-card">
              <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <span style="font-size: 0.9375rem; font-weight: 700; color: #0f172a; font-family: monospace;">${this.escapeHtml(sig.ticker || '—')}</span>
                  <span style="font-size: 0.6875rem; font-weight: 700; padding: 2px 6px; border-radius: 4px; background: ${badgeBg}; color: ${badgeColor};">${this.escapeHtml(sig.action || '')}</span>
                </div>
                <span style="font-size: 0.75rem; font-weight: 600; color: #059669;">Confidence: ${Math.round((sig.confidence || 0) * 100)}%</span>
              </div>
              <div style="display: flex; gap: 16px; font-size: 0.75rem; color: #64748b; margin-bottom: 6px;">
                <span>Target: <strong>$${typeof sig.target_price === 'number' ? sig.target_price.toFixed(2) : '—'}</strong></span>
                <span>Stop: <strong>$${typeof sig.stop_loss === 'number' ? sig.stop_loss.toFixed(2) : '—'}</strong></span>
              </div>
              <div style="font-size: 0.75rem; color: #334155; line-height: 1.4;">${this.escapeHtml(sig.rationale || '')}</div>
            </div>
          `;
        }).join('');

    // Logs Console
    let logsHtml = '';
    if (logError) {
      logsHtml = `
        <div style="padding: 10px 12px; border-radius: 4px; background: #fffbeb; border: 1px solid #fde68a; color: #92400e; font-size: 0.75rem; margin-bottom: 8px;">
          ${this.escapeHtml(logError)}
        </div>
      `;
    }
    if (logs.length > 0) {
      const lines = logs.map((log) => {
        const lvl = (log.level || 'INFO').toUpperCase();
        return `<div class="muse-log-line"><span class="muse-log-level-${lvl}">[${this.escapeHtml(lvl)}]</span> <span style="color: #94a3b8;">${this.escapeHtml(log.timestamp || '')}</span> — ${this.escapeHtml(log.message || '')}</div>`;
      }).join('');
      logsHtml += `<div class="muse-logs-console">${lines}</div>`;
    } else if (!logError) {
      logsHtml += '<div style="font-size: 0.8125rem; color: #94a3b8; font-style: italic;">No execution logs found for this run.</div>';
    }

    this.contentEl.innerHTML = `
      <div style="margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center;">
        <span style="display: inline-block; font-size: 0.6875rem; font-weight: 700; text-transform: uppercase; padding: 2px 8px; border-radius: 9999px; background: ${statusBg}; color: ${statusText}; border: 1px solid ${statusBorder};">
          ${this.escapeHtml(detail.status || 'unknown')}
        </span>
        <span style="font-size: 0.75rem; color: #64748b;">Duration: <strong>${typeof detail.duration_seconds === 'number' ? detail.duration_seconds.toFixed(1) + 's' : '—'}</strong></span>
      </div>

      ${failureBannerHtml}

      <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 12px; margin-bottom: 16px; font-size: 0.75rem; color: #475569;">
        <div style="margin-bottom: 4px;"><strong>Portfolio:</strong> <code>${this.escapeHtml(detail.portfolio || '—')}</code></div>
        <div style="margin-bottom: 4px;"><strong>Model Used:</strong> <code>${this.escapeHtml(detail.model_used || 'None (Synthetic)')}</code></div>
        <div><strong>Timestamp:</strong> ${this.escapeHtml(detail.timestamp || '—')}</div>
      </div>

      <div style="font-size: 0.8125rem; color: #334155; line-height: 1.5; margin-bottom: 16px;">
        ${this.escapeHtml(detail.summary || '')}
      </div>

      <div class="muse-section-title">Execution Phases (${phases.length})</div>
      <div class="muse-phases-list">${phasesHtml}</div>

      <div class="muse-section-title">Trade Signals (${signals.length})</div>
      <div class="muse-signals-list">${signalsHtml}</div>

      <div class="muse-section-title">Diagnostic Logs</div>
      <div class="muse-logs-section">${logsHtml}</div>
    `;
  }

  /**
   * Helper to simulate UI states for offline testing.
   * @param {'loading'|'success_completed'|'success_failed'|'not_found_404'|'partial_log_error'} stateName
   */
  simulateState(stateName) {
    this.panelEl.classList.add('active');
    this.overlayEl.classList.add('active');
    this.isOpen = true;

    switch (stateName.toLowerCase()) {
      case 'loading':
        this.showLoading();
        break;
      case 'not_found_404':
        this.showNotFound('run-99999999-999999');
        break;
      case 'success_failed':
        this.showSuccess(
          {
            run_id: 'run-20261102-080000',
            timestamp: '2026-11-02T08:00:00Z',
            agent: 'Meta Muse (Synthetic)',
            portfolio: 'paper_news',
            status: 'failed',
            duration_seconds: 3.1,
            model_used: null,
            is_synthetic: true,
            summary: 'Execution aborted due to upstream network failure.',
            failure_reason: 'Synthetic simulation: HTTP 504 Gateway Timeout while contacting news feed.',
            phases: [
              {
                phase_name: 'data_ingestion',
                status: 'failed',
                duration_seconds: 3.1,
                details: 'HTTP 504 Gateway Timeout while contacting mock news feed.',
              },
            ],
            signals: [],
          },
          [
            { timestamp: '2026-11-02T08:00:01Z', level: 'INFO', message: 'Scan initiated for paper_news.' },
            { timestamp: '2026-11-02T08:00:03Z', level: 'ERROR', message: 'Synthetic simulation: HTTP 504 Gateway Timeout while contacting news feed.' },
          ]
        );
        break;
      case 'partial_log_error':
        this.showSuccess(
          {
            run_id: 'run-20261102-090000',
            timestamp: '2026-11-02T09:00:00Z',
            agent: 'Meta Muse (Synthetic)',
            portfolio: 'paper_momentum',
            status: 'completed',
            duration_seconds: 12.4,
            model_used: 'deepseek-ai/deepseek-v4-flash-0731',
            is_synthetic: true,
            summary: 'Market check completed. Scanned 15 tickers, 2 signals generated.',
            failure_reason: null,
            phases: [
              { phase_name: 'data_ingestion', status: 'completed', duration_seconds: 3.2, details: 'Synthetic quotes fetched.' },
            ],
            signals: [
              { ticker: 'AAPL', action: 'BUY', confidence: 0.88, target_price: 235.5, stop_loss: 222.0, rationale: 'Synthetic momentum.' },
            ],
          },
          [],
          'Logs endpoint returned 404 Not Found'
        );
        break;
      case 'success_completed':
      default:
        this.showSuccess(
          {
            run_id: 'run-20261102-090000',
            timestamp: '2026-11-02T09:00:00Z',
            agent: 'Meta Muse (Synthetic)',
            portfolio: 'paper_momentum',
            status: 'completed',
            duration_seconds: 12.4,
            model_used: 'deepseek-ai/deepseek-v4-flash-0731',
            is_synthetic: true,
            summary: 'Market check completed. Scanned 15 tickers, 2 signals generated.',
            failure_reason: null,
            phases: [
              { phase_name: 'data_ingestion', status: 'completed', duration_seconds: 3.2, details: 'Fetched synthetic quotes for 15 tickers.' },
              { phase_name: 'signal_generation', status: 'completed', duration_seconds: 6.8, details: '2 momentum breakout signals identified (synthetic).' },
              { phase_name: 'risk_filter', status: 'completed', duration_seconds: 2.4, details: 'All position sizing checks passed.' },
            ],
            signals: [
              { ticker: 'AAPL', action: 'BUY', confidence: 0.88, target_price: 235.5, stop_loss: 222.0, rationale: 'Breakout above 20-day EMA (synthetic).' },
              { ticker: 'NVDA', action: 'BUY', confidence: 0.82, target_price: 145.0, stop_loss: 134.0, rationale: 'Bullish continuation pattern (synthetic).' },
            ],
          },
          [
            { timestamp: '2026-11-02T09:00:01Z', level: 'INFO', message: 'Initiated Meta Muse scheduled market scan (synthetic test).' },
            { timestamp: '2026-11-02T09:00:10Z', level: 'INFO', message: 'Generated BUY signal for AAPL (confidence: 0.88).' },
            { timestamp: '2026-11-02T09:00:11Z', level: 'INFO', message: 'Generated BUY signal for NVDA (confidence: 0.82).' },
          ]
        );
        break;
    }
  }

  /**
   * Sanitizes strings to prevent XSS injection.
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
  module.exports = { MuseRunDrawer };
} else if (typeof window !== 'undefined') {
  window.MuseRunDrawer = MuseRunDrawer;
}
