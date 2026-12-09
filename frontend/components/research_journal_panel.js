(function (global) {
  'use strict';

  const t = (source, ...values) => global.KabujiUI?.t(source, ...values)
    ?? source.replace(/\{(\d+)\}/g, (match, index) => index < values.length ? String(values[index]) : match);

  const RUN_STATUSES = new Set(['running', 'succeeded', 'failed', 'skipped']);
  const ACTIONS = new Set(['BUY', 'SELL', 'HOLD', 'NO_ACTION']);
  const MAX_TEXT = 4000;
  const MAX_SHORT = 128;
  const MAX_URLS = 20;

  function codePointLength(value) {
    return Array.from(value).length;
  }

  function hasControl(value) {
    for (let i = 0; i < value.length; i++) {
      const c = value.charCodeAt(i);
      if (c === 0 || c < 32 || c === 127) return true;
    }
    return false;
  }

  function isIdentifier(value) {
    if (typeof value !== 'string' || value.length === 0 || value.length > 128) return false;
    for (let i = 0; i < value.length; i++) {
      const c = value.charCodeAt(i);
      if (!((c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c === 95 || c === 46 || c === 45)) return false;
    }
    return true;
  }

  function validateIdentifier(value, name) {
    if (!isIdentifier(value)) throw new Error('Malformed ' + name);
    return value;
  }

  function nonEmpty(value) {
    return typeof value === 'string' && value.trim().length > 0;
  }

  function optionalText(value, max) {
    if (value === null || value === undefined) return null;
    if (typeof value !== 'string' || codePointLength(value) > max) throw new Error('Malformed bounded text field');
    return value;
  }

  function versionOrTicker(value) {
    if (value === null || value === undefined) return null;
    if (typeof value !== 'string' || value.length === 0 || codePointLength(value) > MAX_SHORT) throw new Error('Malformed short text field');
    return value;
  }

  function isCanonicalTimestamp(value) {
    if (typeof value !== 'string' || value.length !== 27) return false;
    if (value[4] !== '-' || value[7] !== '-' || value[10] !== 'T' ||
        value[13] !== ':' || value[16] !== ':' || value[19] !== '.' || value[26] !== 'Z') return false;
    for (let i = 0; i < 27; i++) {
      if (i === 4 || i === 7 || i === 10 || i === 13 || i === 16 || i === 19 || i === 26) continue;
      const c = value.charCodeAt(i);
      if (c < 48 || c > 57) return false;
    }
    const year = Number(value.slice(0, 4));
    if (year < 1 || year > 9999) return false;
    const month = Number(value.slice(5, 7));
    const day = Number(value.slice(8, 10));
    const hour = Number(value.slice(11, 13));
    const minute = Number(value.slice(14, 16));
    const second = Number(value.slice(17, 19));
    const micro = value.slice(20, 26);
    if (month < 1 || month > 12 || day < 1 || day > 31) return false;
    if (hour > 23 || minute > 59 || second > 59) return false;
    const millis = Number(micro.slice(0, 3));
    const date = new Date(0);
    date.setUTCFullYear(year, month - 1, day);
    date.setUTCHours(hour, minute, second, millis);
    const iso = date.toISOString();
    return iso.slice(0, 23) === value.slice(0, 19) + '.' + micro.slice(0, 3);
  }

  function optionalTimestamp(value) {
    if (value === null || value === undefined) return null;
    if (!isCanonicalTimestamp(value)) throw new Error('Malformed timestamp field');
    return value;
  }

  function safeUrl(value) {
    if (typeof value !== 'string' || value.length === 0 || codePointLength(value) > 2048 || hasControl(value)) return false;
    try {
      const u = new URL(value);
      return (u.protocol === 'http:' || u.protocol === 'https:') && u.username === '' && u.password === '';
    } catch (_) {
      return false;
    }
  }

  function sourceUrls(value) {
    if (!Array.isArray(value) || value.length > MAX_URLS || value.some(function (u) { return !safeUrl(u); })) throw new Error('Unsafe source URL rejected');
    return value.slice();
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function meta(label, value) {
    const row = el('div', 'rj-meta');
    row.append(el('strong', 'rj-meta-label', label + ': '), el('span', 'rj-meta-value', value === null || value === undefined ? '—' : String(value)));
    return row;
  }

  function retryButton(label, handler) {
    const b = el('button', 'rj-retry', label);
    b.type = 'button';
    b.addEventListener('click', handler);
    return b;
  }

  class ResearchJournalPanel {
    constructor(containerElement, options) {
      options = options || {};
      if (typeof containerElement === 'string') {
        if (containerElement.charAt(0) === '#') containerElement = containerElement.substring(1);
        containerElement = document.getElementById(containerElement);
      }
      if (!containerElement || !containerElement.appendChild) throw new Error('ResearchJournalPanel requires a container element');
      const provider = options.provider;
      if (!provider || typeof provider.listRuns !== 'function' || typeof provider.listDecisions !== 'function') throw new Error('ResearchJournalPanel requires provider.listRuns and provider.listDecisions');
      const portfolio = options.portfolio === undefined ? null : options.portfolio;
      if (portfolio !== null) validateIdentifier(portfolio, 'portfolio');
      this.container = containerElement;
      this.provider = provider;
      this.portfolio = portfolio;
      this.selectedRunId = null;
      this.runs = [];
      this.decisions = [];
      this.loadingRuns = false;
      this.loadingDecisions = false;
      this.hasLoadedRuns = false;
      this.error = null;
      this.errorDecisions = null;
      this.runToken = 0;
      this.decisionToken = 0;
      this.destroyed = false;
      this.currentView = 'journal';
      this.briefingData = null;
      this.loadingBriefing = false;
      this.errorBriefing = null;
      this.briefingDate = null;
      this.dataSource = ['api', 'synthetic'].includes(options.dataSource) ? options.dataSource : 'unknown';
      this.mode = ['paper', 'live'].includes(options.mode) ? options.mode : null;
      this.onNavigateOrder = typeof options.onNavigateOrder === 'function' ? options.onNavigateOrder : null;
      this.freshnessToken = 0;
      this.briefingToken = 0;
      this.navigationToken = 0;
      this.navigationError = null;
      this.navigationLoading = false;
      this.returnBriefing = null;
      this.focusDecisionId = null;
      this.buildDom();
      this.render();
    }

    buildDom() {
      const root = el('div', 'rj-panel');
      const header = el('div', 'rj-header');
      this.freshnessEl = el('span', 'rj-freshness', t("Freshness: Unknown"));
      this.sourceBadge = el('span', 'rj-badge');
      this.titleEl = el('h2', 'rj-title', t('Research Journal'));
      header.append(this.titleEl, this.sourceBadge, this.freshnessEl);
      this.setMode(this.mode);
      root.append(header);
      const portfolioLine = el('div', 'rj-portfolio');
      this.portfolioLabel = el('span', 'rj-label', t('Portfolio:') + ' ');
      portfolioLine.append(this.portfolioLabel);
      this.portfolioEl = el('span', 'rj-portfolio-value');
      portfolioLine.append(this.portfolioEl);
      root.append(portfolioLine);
      const actions = el('div', 'rj-actions');
      this.refreshBtn = el('button', 'rj-refresh', t("Refresh"));
      this.refreshBtn.type = 'button';
      this.refreshBtn.addEventListener('click', () => this.refresh());
      actions.append(this.refreshBtn);
      if (typeof this.provider.getDailyBriefing === 'function') {
        this.briefingToggleBtn = el('button', 'rj-briefing-toggle', t("Daily Briefing"));
        this.briefingToggleBtn.type = 'button';
        this.briefingToggleBtn.addEventListener('click', () => this.toggleView());
        actions.append(this.briefingToggleBtn);
      }
      root.append(actions);
      this.backBriefingBtn = retryButton(t("← กลับสรุปวันที่เดิม"), () => this.returnToBriefing());
      this.backBriefingBtn.className = 'rj-back rj-hidden';
      actions.append(this.backBriefingBtn);
      this.navigationStatusEl = el('div', 'rj-navigation-status');
      this.navigationStatusEl.setAttribute('role', 'status');
      this.navigationStatusEl.setAttribute('aria-live', 'polite');
      root.append(this.navigationStatusEl);
      this.statusEl = el('div', 'rj-status');
      this.statusEl.setAttribute('role', 'status');
      this.statusEl.setAttribute('aria-live', 'polite');
      root.append(this.statusEl);
      this.runsEl = el('section', 'rj-runs');
      this.detailEl = el('section', 'rj-detail');
      this.briefingEl = el('section', 'rj-briefing rj-hidden');
      root.append(this.runsEl, this.detailEl, this.briefingEl);
      this.root = root;
      this.container.appendChild(root);
    }

    updateFreshness(data) {
      if (this.destroyed || !this.freshnessEl) return;
      if (data && data.overall_freshness) {
        this.freshnessStatus = data.overall_freshness;
        this.freshnessReceivedAt = new Date().toISOString();
        this.renderFreshnessLabel();
        this.freshnessEl.className = 'rj-freshness rj-freshness-' + String(data.overall_freshness).toLowerCase();
        this.freshnessEl.setAttribute('data-state', 'ready');
      }
    }

    renderFreshnessLabel() {
      if (this.freshnessStatus) {
        this.freshnessEl.textContent = t('Freshness:') + ' ' + this.freshnessStatus;
        this.freshnessEl.setAttribute('title', t('รับผลตรวจของพอร์ต') + ' ' + this.portfolio + ' ' + t('เมื่อ') + ' ' + this.freshnessReceivedAt);
      } else if (this.freshnessEl.getAttribute('data-state') === 'error') {
        this.freshnessEl.textContent = t('Freshness: Unknown — โหลดผลตรวจไม่สำเร็จ');
        this.freshnessEl.setAttribute('title', t('ยังไม่มีผลตรวจปัจจุบันของพอร์ตที่เลือก'));
      } else {
        const checking = this.freshnessEl.getAttribute('data-state') === 'loading';
        this.freshnessEl.textContent = t('Freshness: Unknown') + (checking ? ' ' + t('— กำลังตรวจ') : '');
        this.freshnessEl.setAttribute('title', t('ยังไม่มีผลตรวจปัจจุบันของพอร์ตที่เลือก'));
      }
    }

    refreshLabels() {
      if (this.destroyed) return;
      this.titleEl.textContent = t('Research Journal');
      this.portfolioLabel.textContent = t('Portfolio:') + ' ';
      this.refreshBtn.textContent = t('Refresh');
      this.backBriefingBtn.textContent = t('← กลับสรุปวันที่เดิม');
      this.setMode(this.mode);
      this.renderFreshnessLabel();
      this.render();
    }

    setMode(mode) {
      this.mode = ['paper', 'live'].includes(mode) ? mode : null;
      if (this.sourceBadge) {
        const source = this.dataSource === 'synthetic' ? t('SYNTHETIC PREVIEW') : this.dataSource === 'api' ? t("API ของระบบ") : t("แหล่งข้อมูลไม่ระบุ / UNKNOWN");
        this.sourceBadge.textContent = source + (this.mode ? ' · ' + this.mode.toUpperCase() : " " + t("· ยังไม่ทราบโหมด"));
      }
    }

    loadFreshness() {
      const token = ++this.freshnessToken;
      const portfolio = this.portfolio;
      this.freshnessStatus = null;
      this.freshnessEl.className = 'rj-freshness';
      this.freshnessEl.setAttribute('data-state', portfolio ? 'loading' : 'unknown');
      this.renderFreshnessLabel();
      if (!portfolio || typeof this.provider.getFreshness !== 'function') {
        this.freshnessEl.setAttribute('data-state', 'unknown');
        this.renderFreshnessLabel();
        return;
      }
      Promise.resolve().then(() => this.provider.getFreshness({ portfolio })).then((data) => {
        if (this.destroyed || token !== this.freshnessToken || portfolio !== this.portfolio) return;
        if (!data || !['FRESH', 'STALE', 'UNKNOWN', 'MIXED'].includes(data.overall_freshness)) throw new Error('Unknown freshness response');
        this.updateFreshness(data);
      }).catch(() => {
        if (this.destroyed || token !== this.freshnessToken || portfolio !== this.portfolio) return;
        this.freshnessEl.className = 'rj-freshness rj-freshness-error';
        this.freshnessEl.setAttribute('data-state', 'error');
        this.renderFreshnessLabel();
      });
    }

    setPortfolio(portfolio) {
      if (this.destroyed) return;
      if (portfolio !== null) validateIdentifier(portfolio, 'portfolio');
      this.portfolio = portfolio;
      this.setMode(null);
      this.briefingToken++;
      this.briefingData = null;
      this.errorBriefing = null;
      this.returnBriefing = null;
      this.refresh();
    }

    refresh() {
      if (this.destroyed) return;
      const token = ++this.runToken;
      this.decisionToken++;
      const portfolio = this.portfolio;
      if (portfolio !== null) validateIdentifier(portfolio, 'portfolio');
      this.loadingRuns = true;
      this.hasLoadedRuns = false;
      this.error = null;
      this.runs = [];
      this.selectedRunId = null;
      this.decisions = [];
      this.loadingDecisions = false;
      this.errorDecisions = null;
      this.navigationToken++;
      this.navigationLoading = false;
      this.navigationError = null;
      this.focusDecisionId = null;
      this.loadFreshness();
      this.render();
      if (this.currentView === 'briefing') this.loadBriefing(this.briefingDate);
      if (portfolio === null) return;
      Promise.resolve().then(() => this.provider.listRuns({ portfolio: portfolio, limit: 50, after_id: null })).then((data) => {
        if (this.destroyed || token !== this.runToken) return;
        try {
          this.runs = this.validateRuns(data, portfolio);
        } catch (err) {
          this.failRuns(err, token);
          return;
        }
        this.loadingRuns = false;
        this.hasLoadedRuns = true;
        this.render();
      }, (err) => this.failRuns(err, token));
    }

    failRuns(err, token) {
      if (this.destroyed || token !== this.runToken) return;
      this.loadingRuns = false;
      this.hasLoadedRuns = true;
      this.error = this.safeMessage(err);
      this.render();
    }

    selectRun(runId) {
      if (this.destroyed) return;
      const portfolio = this.portfolio;
      if (portfolio === null) throw new Error('No portfolio selected');
      validateIdentifier(runId, 'run_id');
      if (!this.runs.some((r) => r.run_id === runId && r.portfolio === portfolio)) throw new Error('Selected run is not in the current portfolio run list');
      this.navigationToken++;
      this.navigationError = null;
      this.navigationLoading = false;
      this.focusDecisionId = null;
      this.selectedRunId = runId;
      return this.loadDecisions(runId).then(() => {
        if (!this.destroyed && this.portfolio === portfolio && this.selectedRunId === runId) this.focusDetail();
      });
    }

    loadDecisions(runId) {
      const token = ++this.decisionToken;
      const portfolio = this.portfolio;
      validateIdentifier(portfolio, 'portfolio');
      validateIdentifier(runId, 'run_id');
      this.loadingDecisions = true;
      this.errorDecisions = null;
      this.decisions = [];
      this.render();
      return Promise.resolve().then(() => this.provider.listDecisions({ portfolio: portfolio, run_id: runId, limit: 50, after_id: null })).then((data) => {
        if (this.destroyed || token !== this.decisionToken) return;
        try {
          this.decisions = this.validateDecisions(data, portfolio, runId);
        } catch (err) {
          this.failDecisions(err, token);
          return;
        }
        this.loadingDecisions = false;
        this.render();
      }, (err) => this.failDecisions(err, token));
    }

    failDecisions(err, token) {
      if (this.destroyed || token !== this.decisionToken) return;
      this.loadingDecisions = false;
      this.errorDecisions = this.safeMessage(err);
      this.render();
    }

    safeMessage(err) {
      return String(err && err.message ? err.message : 'Unknown error').slice(0, 300);
    }

    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      this.runToken++;
      this.decisionToken++;
      this.briefingToken++;
      this.freshnessToken++;
      this.navigationToken++;
      if (this.container && this.root && this.root.parentNode === this.container) this.container.removeChild(this.root);
      this.container = null;
      this.root = null;
      this.freshnessEl = null;
    }

    validateEnvelope(data) {
      if (!data || typeof data !== 'object' || Array.isArray(data) || !Array.isArray(data.items) || !Object.prototype.hasOwnProperty.call(data, 'next_cursor')) throw new Error('Malformed list envelope');
      if (data.next_cursor !== null) validateIdentifier(data.next_cursor, 'next_cursor');
    }

    validateRuns(data, portfolio) {
      this.validateEnvelope(data);
      validateIdentifier(portfolio, 'portfolio');
      const seen = new Set();
      const runs = [];
      data.items.forEach((item) => {
        if (!item || typeof item !== 'object' || Array.isArray(item)) throw new Error('Malformed run record');
        validateIdentifier(item.run_id, 'run_id');
        validateIdentifier(item.idempotency_key, 'idempotency_key');
        validateIdentifier(item.portfolio, 'portfolio');
        if (item.portfolio !== portfolio) throw new Error('Run portfolio mismatch');
        if (!RUN_STATUSES.has(item.status)) throw new Error('Unknown run status');
        if (seen.has(item.run_id)) throw new Error('Duplicate run id');
        seen.add(item.run_id);
        const schedStatus = item.schedule_status || (item.schedule_classification ? item.schedule_classification.schedule_status : null);
        const run = {
          run_id: item.run_id,
          idempotency_key: item.idempotency_key,
          portfolio: item.portfolio,
          status: item.status,
          strategy_version: versionOrTicker(item.strategy_version),
          rule_version: versionOrTicker(item.rule_version),
          scheduled_at: optionalTimestamp(item.scheduled_at),
          started_at: optionalTimestamp(item.started_at),
          finished_at: optionalTimestamp(item.finished_at),
          summary: optionalText(item.summary, MAX_TEXT),
          error_summary: optionalText(item.error_summary, MAX_TEXT),
          schedule_status: schedStatus ? String(schedStatus) : null
        };
        if (run.started_at !== null && run.finished_at !== null && Date.parse(run.finished_at) < Date.parse(run.started_at)) throw new Error('Run timestamps out of order');
        runs.push(run);
      });
      return runs;
    }

    validateDecisions(data, portfolio, runId) {
      this.validateEnvelope(data);
      validateIdentifier(portfolio, 'portfolio');
      validateIdentifier(runId, 'run_id');
      const seen = new Set();
      const decisions = [];
      data.items.forEach((item) => {
        if (!item || typeof item !== 'object' || Array.isArray(item)) throw new Error('Malformed decision record');
        validateIdentifier(item.decision_id, 'decision_id');
        validateIdentifier(item.idempotency_key, 'idempotency_key');
        validateIdentifier(item.run_id, 'run_id');
        if (item.run_id !== runId) throw new Error('Decision run mismatch');
        validateIdentifier(item.portfolio, 'portfolio');
        if (item.portfolio !== portfolio) throw new Error('Decision portfolio mismatch');
        if (!ACTIONS.has(item.action)) throw new Error('Unknown decision action');
        const orderRef = (item.order_ref !== null && item.order_ref !== undefined) ? validateIdentifier(item.order_ref, 'order_ref') : null;
        if (seen.has(item.decision_id)) throw new Error('Duplicate decision id');
        seen.add(item.decision_id);
        decisions.push({
          decision_id: item.decision_id,
          idempotency_key: item.idempotency_key,
          run_id: item.run_id,
          portfolio: item.portfolio,
          action: item.action,
          source_urls: sourceUrls(item.source_urls),
          ticker: versionOrTicker(item.ticker),
          thesis: optionalText(item.thesis, MAX_TEXT),
          rule_version: versionOrTicker(item.rule_version),
          source_ts: optionalTimestamp(item.source_ts),
          market_ts: optionalTimestamp(item.market_ts),
          observed_ts: optionalTimestamp(item.observed_ts),
          order_ref: orderRef
        });
      });
      return decisions;
    }

    toggleView() {
      this.showView(this.currentView === 'journal' ? 'briefing' : 'journal');
    }

    showView(view) {
      if (this.destroyed || !['journal', 'briefing'].includes(view)) return;
      this.navigationToken++;
      this.navigationLoading = false;
      this.navigationError = null;
      this.currentView = view;
      if (view === 'briefing' && !this.briefingData) this.loadBriefing(this.briefingDate);
      else if (view === 'journal' && !this.hasLoadedRuns && !this.loadingRuns) this.refresh();
      else this.render();
    }

    returnToBriefing() {
      if (!this.returnBriefing || this.returnBriefing.portfolio !== this.portfolio) return;
      this.briefingDate = this.returnBriefing.date;
      this.showView('briefing');
      this.focusCurrentView();
    }

    focusDetail() {
      if (this.destroyed || !this.detailEl) return;
      let target = this.detailEl;
      if (this.focusDecisionId && typeof target.querySelector === 'function') {
        target = target.querySelector('[data-decision-id="' + this.focusDecisionId + '"]') || target;
      }
      target.setAttribute('tabindex', '-1');
      if (typeof target.focus === 'function') target.focus();
    }

    focusCurrentView() {
      if (this.currentView !== 'briefing') { this.focusDetail(); return; }
      if (this.destroyed || !this.briefingEl) return;
      this.briefingEl.setAttribute('tabindex', '-1');
      if (typeof this.briefingEl.focus === 'function') this.briefingEl.focus();
    }

    async openEvidence(evidence, expectedPortfolio) {
      if (this.destroyed || !this.portfolio || (expectedPortfolio && expectedPortfolio !== this.portfolio)) return false;
      const portfolio = this.portfolio;
      const token = ++this.navigationToken;
      const stillCurrent = () => !this.destroyed && token === this.navigationToken && portfolio === this.portfolio;
      this.navigationLoading = true;
      this.navigationError = null;
      this.render();
      try {
        if (!evidence || !['run', 'decision', 'order'].includes(evidence.type)) throw new Error('Unsupported reference');
        const id = validateIdentifier(evidence.id, 'evidence_id');
        if (evidence.portfolio && evidence.portfolio !== portfolio) throw new Error('Portfolio mismatch');
        if (evidence.type === 'order') {
          if (!this.onNavigateOrder) throw new Error('Order navigation unavailable');
          const result = await this.onNavigateOrder({ portfolio, orderId: id });
          if (!stillCurrent()) return false;
          return result !== false;
        }
        let decision = null;
        let runId = id;
        if (evidence.type === 'decision') {
          if (typeof this.provider.getDecision !== 'function') throw new Error('Decision detail unavailable');
          const raw = await this.provider.getDecision(id, { portfolio });
          if (!stillCurrent()) return false;
          if (!raw || raw.decision_id !== id) throw new Error('Decision mismatch');
          runId = validateIdentifier(raw.run_id, 'run_id');
          decision = this.validateDecisions({ items: [raw], next_cursor: null }, portfolio, runId)[0];
        }
        let rawRun;
        if (typeof this.provider.getRun === 'function') rawRun = await this.provider.getRun(runId, { portfolio });
        else rawRun = this.runs.find(r => r.run_id === runId && r.portfolio === portfolio);
        if (!stillCurrent()) return false;
        if (!rawRun || rawRun.run_id !== runId) throw new Error('Run mismatch');
        const run = this.validateRuns({ items: [rawRun], next_cursor: null }, portfolio)[0];
        const response = await this.provider.listDecisions({ portfolio, run_id: runId, limit: 50, after_id: null });
        if (!stillCurrent()) return false;
        const decisions = this.validateDecisions(response, portfolio, runId);
        if (decision && !decisions.some(d => d.decision_id === decision.decision_id)) decisions.unshift(decision);
        if (this.currentView === 'briefing') this.returnBriefing = { portfolio, date: this.briefingDate || (this.briefingData && this.briefingData.date) || null };
        this.runToken++;
        this.decisionToken++;
        this.runs = [run, ...this.runs.filter(r => r.run_id !== runId && r.portfolio === portfolio)];
        this.decisions = decisions;
        this.selectedRunId = runId;
        this.focusDecisionId = decision ? decision.decision_id : null;
        this.loadingRuns = false;
        this.loadingDecisions = false;
        this.hasLoadedRuns = true;
        this.error = null;
        this.errorDecisions = null;
        this.currentView = 'journal';
        return true;
      } catch (_) {
        if (stillCurrent()) this.navigationError = t("เปิดรายการไม่สำเร็จ: ไม่พบข้อมูลหรือไม่มีสิทธิ์ในพอร์ตนี้ กรุณารีเฟรชแล้วลองอีกครั้ง");
        return false;
      } finally {
        if (stillCurrent()) {
          this.navigationLoading = false;
          this.render();
          if (!this.navigationError && this.currentView === 'journal') this.focusDetail();
          else if (this.navigationError) {
            this.navigationStatusEl.setAttribute('tabindex', '-1');
            if (typeof this.navigationStatusEl.focus === 'function') this.navigationStatusEl.focus();
          }
        }
      }
    }

    loadBriefing(date) {
      if (this.destroyed) return;
      const portfolio = this.portfolio;
      if (!portfolio || typeof this.provider.getDailyBriefing !== 'function') return;
      const token = ++this.briefingToken;
      this.loadingBriefing = true;
      this.errorBriefing = null;
      this.briefingDate = date || null;
      this.render();
      return Promise.resolve()
        .then(() => this.provider.getDailyBriefing({ portfolio: portfolio, date: date || null }))
        .then((data) => {
          if (this.destroyed || token !== this.briefingToken || portfolio !== this.portfolio) return;
          this.briefingData = data;
          this.loadingBriefing = false;
          this.render();
        })
        .catch((err) => {
          if (this.destroyed || token !== this.briefingToken || portfolio !== this.portfolio) return;
          this.loadingBriefing = false;
          this.errorBriefing = this.safeMessage(err);
          this.render();
        });
    }

    render() {
      if (this.destroyed || !this.root) return;
      this.portfolioEl.textContent = this.portfolio || t('No portfolio selected');
      this.navigationStatusEl.textContent = this.navigationError || (this.navigationLoading ? t("กำลังเปิดรายละเอียดในพอร์ตที่เลือก…") : '');
      this.navigationStatusEl.className = 'rj-navigation-status' + (this.navigationError ? ' rj-error' : '');
      this.backBriefingBtn.className = this.returnBriefing && this.returnBriefing.portfolio === this.portfolio && this.currentView === 'journal' ? 'rj-back' : 'rj-back rj-hidden';
      if (this.briefingToggleBtn) this.briefingToggleBtn.textContent = t(this.currentView === 'briefing' ? 'View Runs & Decisions' : 'Daily Briefing');
      if (this.currentView === 'briefing') {
        this.runsEl.className = 'rj-runs rj-hidden';
        this.detailEl.className = 'rj-detail rj-hidden';
        this.briefingEl.className = 'rj-briefing';
        this.statusEl.textContent = t("Viewing Daily Research Briefing");
        this.renderBriefing();
        return;
      }
      this.runsEl.className = 'rj-runs';
      this.detailEl.className = 'rj-detail';
      this.briefingEl.className = 'rj-briefing rj-hidden';
      if (!this.portfolio) this.statusEl.textContent = t("Select a portfolio to load research runs.");
      else if (this.loadingRuns) this.statusEl.textContent = t("Loading runs…");
      else if (this.error) this.statusEl.textContent = this.error;
      else if (!this.hasLoadedRuns) this.statusEl.textContent = t("Ready. Press Refresh to load runs.");
      else if (this.runs.length === 0) this.statusEl.textContent = t("No runs found for this portfolio.");
      else this.statusEl.textContent = t('{0} run(s) loaded.', this.runs.length);
      this.renderRuns();
      this.renderDetail();
    }

    renderBriefing() {
      this.briefingEl.textContent = '';
      this.briefingEl.append(el('h3', 'rj-section-title', t("Daily Research Briefing")));
      if (!this.portfolio) {
        this.briefingEl.append(el('p', 'rj-prompt', t("Choose a portfolio to view daily briefing.")));
        return;
      }
      if (this.loadingBriefing) {
        this.briefingEl.append(el('p', 'rj-loading', t("Loading daily briefing…")));
        return;
      }
      if (this.errorBriefing) {
        const box = el('div', 'rj-error');
        box.append(el('p', 'rj-error-text', this.errorBriefing), retryButton(t("Retry"), () => this.loadBriefing(this.briefingDate)));
        this.briefingEl.append(box);
        return;
      }
      const data = this.briefingData;
      if (!data) {
        this.briefingEl.append(el('p', 'rj-empty', t("No briefing data loaded.")));
        return;
      }

      const card = el('div', 'rj-briefing-card');
      card.append(
        el('div', 'rj-briefing-header', 'Date: ' + data.date + ' | Market Session: ' + data.market_session + (data.is_holiday ? ' (NYSE Holiday)' : '')),
        el('p', 'rj-briefing-narrative', data.summary_narrative)
      );

      // KPIs
      const kpis = el('div', 'rj-briefing-kpis');
      const rTotal = data.runs_summary ? data.runs_summary.total : 0;
      const dTotal = data.decisions_summary ? data.decisions_summary.total : 0;
      const oTotal = data.orders_summary ? data.orders_summary.total_orders : 0;
      const fStatus = data.freshness_summary ? (data.freshness_summary.overall_freshness || data.freshness_summary.overall_status || 'UNKNOWN') : 'UNKNOWN';
      kpis.append(
        meta(t("Runs Executed"), String(rTotal)),
        meta(t("Decisions Made"), String(dTotal)),
        meta(t("Paper Orders"), String(oTotal)),
        meta(t("Data Freshness"), String(fStatus))
      );
      card.append(kpis);

      // Evidence links
      const evSection = el('div', 'rj-briefing-evidence');
      evSection.append(el('h4', 'rj-subtitle', t("Evidence Links (DB-Derived)")));
      const evLinks = data.evidence_links || [];
      if (evLinks.length === 0) {
        evSection.append(el('p', 'rj-empty', t("No evidence records for this date.")));
      } else {
        const evList = el('ul', 'rj-evidence-list');
        evLinks.forEach((ev) => {
          const item = el('li', 'rj-evidence-item');
          const badge = el('span', 'rj-evidence-badge rj-badge-' + (ev.type || 'unknown'), '[' + String(ev.type || '').toUpperCase() + ']');
          const text = el('button', 'rj-evidence-label rj-reference', ' ' + (ev.label || ev.id));
          text.type = 'button';
          const portfolio = this.portfolio;
          text.addEventListener('click', () => this.openEvidence(ev, portfolio));
          item.append(badge, text);
          evList.append(item);
        });
        evSection.append(evList);
      }
      card.append(evSection);
      this.briefingEl.append(card);
    }

    renderRuns() {
      this.runsEl.textContent = '';
      this.runsEl.append(el('h3', 'rj-section-title', t("Runs")));
      if (!this.portfolio) {
        this.runsEl.append(el('p', 'rj-prompt', t("Choose a portfolio to continue.")));
        return;
      }
      if (this.loadingRuns) {
        this.runsEl.append(el('p', 'rj-loading', t("Loading runs…")));
        return;
      }
      if (this.error) {
        const box = el('div', 'rj-error');
        box.append(el('p', 'rj-error-text', this.error), retryButton(t("Retry"), () => this.refresh()));
        this.runsEl.append(box);
        return;
      }
      if (!this.hasLoadedRuns) {
        this.runsEl.append(el('p', 'rj-empty', t("Press Refresh to load runs.")));
        return;
      }
      if (this.runs.length === 0) {
        this.runsEl.append(el('p', 'rj-empty', t("No runs found for this portfolio.")));
        return;
      }
      const list = el('ul', 'rj-run-list');
      this.runs.forEach((run) => {
        const item = el('li', 'rj-run-item');
        const schedSuffix = run.schedule_status ? ' [' + run.schedule_status + ']' : '';
        const button = el('button', 'rj-run-button', run.run_id + ' — ' + run.status + schedSuffix);
        button.type = 'button';
        button.setAttribute('aria-pressed', run.run_id === this.selectedRunId ? 'true' : 'false');
        button.addEventListener('click', () => this.selectRun(run.run_id));
        item.append(button);
        list.append(item);
      });
      this.runsEl.append(list);
    }

    renderDetail() {
      this.detailEl.textContent = '';
      this.detailEl.append(el('h3', 'rj-section-title', t("Run Detail")));
      const run = this.runs.find((r) => r.run_id === this.selectedRunId && r.portfolio === this.portfolio);
      if (!run) {
        this.detailEl.append(el('p', 'rj-prompt', t("Select a run to view details and decisions.")));
        return;
      }
      const box = el('div', 'rj-meta-list');
      box.append(
        meta(t("Status"), run.status),
        meta(t("Portfolio"), run.portfolio),
        meta(t("Started"), run.started_at),
        meta(t("Finished"), run.finished_at),
        meta(t("Scheduled"), run.scheduled_at),
        meta(t("Strategy"), run.strategy_version),
        meta(t("Rule"), run.rule_version),
        meta(t("Summary"), run.summary),
        meta(t("Error"), run.error_summary)
      );
      if (run.schedule_status) {
        box.append(meta(t("Schedule"), run.schedule_status));
      }
      this.detailEl.append(box, el('h4', 'rj-subtitle', t("Decisions")));
      this.renderDecisions(this.detailEl);
    }

    renderDecisions(container) {
      if (this.loadingDecisions) {
        container.append(el('p', 'rj-loading', t("Loading decisions…")));
        return;
      }
      if (this.errorDecisions) {
        const box = el('div', 'rj-error');
        box.append(el('p', 'rj-error-text', this.errorDecisions), retryButton(t("Retry"), () => { if (this.selectedRunId) this.loadDecisions(this.selectedRunId); }));
        container.append(box);
        return;
      }
      if (this.decisions.length === 0) {
        container.append(el('p', 'rj-empty', t("No decisions recorded for this run. An empty result is not an explicit NO_ACTION decision.")));
        return;
      }
      const list = el('ul', 'rj-decision-list');
      this.decisions.forEach((d) => {
        const item = el('li', 'rj-decision-item');
        item.setAttribute('data-decision-id', d.decision_id);
        const head = el('div', 'rj-decision-head');
        head.append(el('span', 'rj-action rj-action-' + d.action.toLowerCase(), d.action), el('span', 'rj-ticker', d.ticker || '—'));
        const metaBox = el('div', 'rj-meta-list');
        metaBox.append(
          meta(t("Decision ID"), d.decision_id),
          meta(t("Rule"), d.rule_version),
          meta(t("Source TS"), d.source_ts),
          meta(t("Market TS"), d.market_ts),
          meta(t("Observed TS"), d.observed_ts)
        );
        const orderRow = el('div', 'rj-meta');
        orderRow.append(el('strong', 'rj-meta-label', t("Order Ref:") + " "));
        if (d.order_ref && this.onNavigateOrder) {
          const ref = el('button', 'rj-reference', d.order_ref);
          ref.type = 'button';
          const portfolio = this.portfolio;
          ref.addEventListener('click', () => this.openEvidence({ type: 'order', id: d.order_ref }, portfolio));
          orderRow.append(ref);
        } else orderRow.append(el('span', 'rj-meta-value', d.order_ref || '—'));
        metaBox.append(orderRow);
        item.append(head, metaBox);
        if (d.thesis) item.append(el('p', 'rj-thesis', d.thesis));
        if (d.source_urls.length > 0) item.append(this.renderSourceLinks(d.source_urls));
        list.append(item);
      });
      container.append(list);
    }

    renderSourceLinks(urls) {
      const list = el('ul', 'rj-source-list');
      urls.forEach((url) => {
        const item = el('li', 'rj-source-item');
        const link = el('a', 'rj-source-link', url);
        link.href = url;
        link.setAttribute('rel', 'noopener noreferrer');
        link.setAttribute('target', '_blank');
        link.addEventListener('click', (event) => {
          if (!safeUrl(url)) event.preventDefault();
        });
        item.append(link);
        list.append(item);
      });
      return list;
    }
  }

  if (typeof window !== 'undefined') window.ResearchJournalPanel = ResearchJournalPanel;
  if (typeof module !== 'undefined' && module.exports) module.exports = { ResearchJournalPanel };
})(typeof window !== 'undefined' ? window : globalThis);
