'use strict';

(function (root) {
  const DEFAULT_DISCLOSURES = {
    beta_mode: 'paper_only',
    real_money_access: false,
    real_brokerage_connected: false,
    simulation_assumptions: {
      starting_paper_cash_usd: 10000.0,
      estimated_fee_model: 'Simulated US equity fee = max($0.20, $0.005 * shares) per fill tranche',
      price_band_limit: '20% fat-finger price band enforcement on limit/tranche executions',
      execution_venue: 'Server-side local paper ledger only (never routed to live brokerage)',
      data_source_note: 'Starter sample artifacts use synthetic walkthrough values unless live market quotes are fetched',
    },
    degraded_and_fail_closed_states: [
      {
        code: 'STALE_QUOTE',
        severity: 'blocking',
        explanation: 'Quote age exceeded configured freshness window or market data was unavailable.',
        recommended_action: 'Do not force execution on stale/unknown data; inspect freshness status before retrying.',
      },
      {
        code: 'UNVERIFIABLE_LEGACY_FEE',
        severity: 'blocking',
        explanation: 'Server refused incremental tranche fill because prior partial fill fee provenance could not be verified from trusted server records.',
        recommended_action: 'Audit the order ledger or start a fresh paper order instead of trusting unverified legacy totals.',
      },
      {
        code: 'unknown_legacy',
        severity: 'informational',
        explanation: 'Historical record lacks a valid server-signed attribution HMAC proof bound to server-owned order fields; agent/provider metadata is suppressed fail-closed.',
        recommended_action: "Only rely on attribution records where attribution_source == 'server_derived'.",
      },
      {
        code: 'TRADING_HALTED',
        severity: 'warning',
        explanation: 'Close-only kill switch is active on the paper portfolio; BUY entries are blocked while SELL exits remain permitted.',
        recommended_action: 'Review drawdown metrics and explicitly re-enable paper trading in portfolio settings when safe.',
      },
    ],
  };

  const TABS = [
    { id: 'onboarding', label: '1. Starter Onboarding' },
    { id: 'disclosures', label: '2. Disclosures & States' },
    { id: 'session', label: '3. Session & Agent Scopes' },
    { id: 'privacy', label: '4. Privacy Export & Delete' },
  ];

  const ALLOWED_BETA_SCOPES = ['agent_read', 'journal_write', 'paper_execute'];

  function el(doc, tag, attrs, text) {
    const node = doc.createElement(tag);
    if (attrs && typeof attrs === 'object') {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined) continue;
        if (key === 'className') {
          node.className = String(value);
        } else if (key === 'disabled') {
          if (value) node.setAttribute('disabled', 'disabled');
        } else if (key === 'type') {
          node.setAttribute('type', String(value));
          node.type = String(value);
        } else {
          node.setAttribute(key, String(value));
        }
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function sanitizeScopes(requestedScopes) {
    if (!Array.isArray(requestedScopes)) return ['agent_read'];
    const filtered = [];
    for (const s of requestedScopes) {
      const clean = String(s || '').trim().toLowerCase();
      if (ALLOWED_BETA_SCOPES.includes(clean) && !filtered.includes(clean)) {
        filtered.push(clean);
      }
    }
    return filtered.length > 0 ? filtered : ['agent_read'];
  }

  function readCsrfCookie(doc) {
    try {
      const raw = typeof doc.cookie === 'string' ? doc.cookie : '';
      const parts = raw.split(';');
      for (const p of parts) {
        const idx = p.indexOf('=');
        if (idx === -1) continue;
        const k = p.slice(0, idx).trim();
        const v = p.slice(idx + 1).trim();
        if (k === 'webool_beta_csrf' && v) {
          return decodeURIComponent(v);
        }
      }
    } catch (_err) {
      return '';
    }
    return '';
  }

  class BetaOnboardingPanel {
    constructor(container, options = {}) {
      if (!container) {
        throw new Error('BetaOnboardingPanel requires a container element');
      }
      this.doc = options.document || (typeof document !== 'undefined' ? document : null);
      if (!this.doc) {
        throw new Error('BetaOnboardingPanel requires a document object');
      }
      this.container = container;
      this.apiBase = String(options.apiBase || '/api/beta').replace(/\/+$/, '');
      this.fetchImpl = options.fetch || (typeof fetch === 'function' ? fetch.bind(globalThis) : null);
      this.onDownloadExport = typeof options.onDownloadExport === 'function' ? options.onDownloadExport : null;
      this.copyToClipboard = typeof options.copyToClipboard === 'function'
        ? options.copyToClipboard
        : (async (textVal) => {
            const nav = root.navigator;
            if (nav && nav.clipboard && typeof nav.clipboard.writeText === 'function') {
              await nav.clipboard.writeText(String(textVal || ''));
              return true;
            }
            return false;
          });

      const disclosures = options.disclosures || DEFAULT_DISCLOSURES;
      this.state = {
        activeTab: 'onboarding',
        disclosuresAccepted: false,
        disclosures: disclosures,
        user: options.initialUser || null,
        csrfToken: options.csrfToken || '',
        betaToken: options.betaToken || '',
        ownedPortfolios: Array.isArray(options.ownedPortfolios) ? options.ownedPortfolios.slice() : [],
        starterResult: options.starterResult || null,
        coreFlowCount: (options.initialUser && Number(options.initialUser.core_flow_completions)) || 0,
        agentCredentials: Array.isArray(options.agentCredentials) ? options.agentCredentials.slice() : [],
        newAgentSecretPreview: null,
        agentSecretRevealed: false,
        exportBundle: null,
        deleteConfirmInput: '',
        deleteReceipt: null,
        statusKind: 'info',
        statusMessage: 'Closed beta sandbox active (paper-only; zero real brokerage connection).',
        loginDraft: { username: '', password: '' },
        recoverDraft: { username: '', recovery_token: '', new_password: '' },
        credDraft: { agent_name: 'beta-agent', scopes: ['agent_read'], provider: 'openai', model: 'gpt-4o-mini', ttl_days: '30' },
        starterDraft: { portfolio: '' },
        selectedDiagnosticCode: 'STALE_QUOTE',
      };
      this.render();
    }

    setTab(tabId) {
      if (TABS.some((t) => t.id === tabId)) {
        this.state.activeTab = tabId;
        this.render();
      }
    }

    setStatus(kind, message) {
      this.state.statusKind = kind || 'info';
      this.state.statusMessage = String(message || '');
    }

    _headersForRequest(isMutation) {
      const headers = { Accept: 'application/json' };
      if (isMutation) {
        headers['Content-Type'] = 'application/json';
      }
      if (this.state.betaToken) {
        headers['X-Beta-Token'] = this.state.betaToken;
      }
      const csrf = this.state.csrfToken || readCsrfCookie(this.doc);
      if (isMutation && csrf) {
        headers['X-CSRF-Token'] = csrf;
      }
      return headers;
    }

    async _apiJson(path, options = {}) {
      if (!this.fetchImpl) {
        throw new Error('No fetch implementation configured');
      }
      const method = (options.method || 'GET').toUpperCase();
      const isMutation = method !== 'GET' && method !== 'HEAD';
      const url = this.apiBase + path;
      const reqInit = {
        method,
        credentials: 'same-origin',
        headers: this._headersForRequest(isMutation),
      };
      if (options.body !== undefined) {
        reqInit.body = JSON.stringify(options.body);
      }
      const resp = await this.fetchImpl(url, reqInit);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const errMsg = data && data.detail ? String(data.detail) : `HTTP ${resp.status}`;
        throw new Error(errMsg);
      }
      if (data && data.csrf_token) {
        this.state.csrfToken = String(data.csrf_token);
      }
      if (data && data.disclosures) {
        this.state.disclosures = data.disclosures;
      }
      return data;
    }

    acceptDisclosures(accepted) {
      this.state.disclosuresAccepted = Boolean(accepted);
      this.setStatus(
        this.state.disclosuresAccepted ? 'good' : 'info',
        this.state.disclosuresAccepted
          ? 'Simulation and paper-only risk disclosures acknowledged.'
          : 'Simulation disclosures acknowledgment cleared.'
      );
      this.render();
    }

    async login(username, password) {
      const cleanUser = String(username !== undefined ? username : this.state.loginDraft.username).trim();
      const cleanPass = String(password !== undefined ? password : this.state.loginDraft.password);
      if (!cleanUser || !cleanPass) {
        this.setStatus('error', 'Username and password are required.');
        this.render();
        return null;
      }
      try {
        const res = await this._apiJson('/auth/login', {
          method: 'POST',
          body: { username: cleanUser, password: cleanPass },
        });
        this.state.user = res.user || null;
        this.state.betaToken = res.session_token || '';
        this.state.csrfToken = res.csrf_token || this.state.csrfToken;
        this.state.ownedPortfolios = Array.isArray(res.owned_portfolios) ? res.owned_portfolios.slice() : [];
        this.state.coreFlowCount = (this.state.user && Number(this.state.user.core_flow_completions)) || 0;
        this.state.loginDraft.password = '';
        this.setStatus('good', `Signed in to closed beta sandbox (${this.state.user ? this.state.user.username : cleanUser}).`);
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Sign-in failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async completeRecovery(username, recoveryToken, newPassword) {
      try {
        const res = await this._apiJson('/auth/recover', {
          method: 'POST',
          body: {
            username: String(username || '').trim(),
            recovery_token: String(recoveryToken || '').trim(),
            new_password: String(newPassword || ''),
          },
        });
        this.state.recoverDraft.recovery_token = '';
        this.state.recoverDraft.new_password = '';
        this.setStatus('good', res.message || 'Recovery token accepted. Sign in with your new password.');
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Recovery failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async logout() {
      try {
        await this._apiJson('/auth/logout', { method: 'POST', body: {} });
      } catch (err) {
        this.setStatus('error', `Logout notice: ${err.message}`);
        this.render();
        return null;
      }
      this.state.user = null;
      this.state.betaToken = '';
      this.state.csrfToken = '';
      this.state.ownedPortfolios = [];
      this.state.newAgentSecretPreview = null;
      this.state.agentSecretRevealed = false;
      this.state.starterResult = null;
      this.state.exportBundle = null;
      this.setStatus('info', 'Signed out. Server session invalidated.');
      this.render();
      return { status: 'logged_out' };
    }

    async startOnboarding(customPortfolio) {
      if (!this.state.disclosuresAccepted) {
        this.setStatus('error', 'Acknowledge the paper-only simulation disclosures before provisioning a starter portfolio.');
        this.render();
        return null;
      }
      const requested = String(customPortfolio !== undefined ? customPortfolio : this.state.starterDraft.portfolio || '').trim();
      const body = { initial_cash_usd: 10000.0 };
      if (requested) body.portfolio = requested;
      try {
        const res = await this._apiJson('/onboarding/start', { method: 'POST', body });
        this.state.starterResult = res;
        if (res.portfolio && !this.state.ownedPortfolios.includes(res.portfolio)) {
          this.state.ownedPortfolios.push(res.portfolio);
        }
        if (this.state.user) {
          this.state.user.onboarding_started_at = res.onboarding_started_at || this.state.user.onboarding_started_at;
          this.state.user.onboarding_completed_at = res.onboarding_completed_at || this.state.user.onboarding_completed_at;
        }
        this.setStatus(
          'good',
          res.created
            ? `Starter paper portfolio '${res.portfolio}' provisioned with $${Number(res.paper_cash_usd || 10000).toFixed(2)} simulated cash.`
            : `Existing starter portfolio '${res.portfolio}' loaded idempotently.`
        );
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Starter onboarding failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async completeCoreFlow(unaided = true) {
      const pf = (this.state.starterResult && this.state.starterResult.portfolio) || this.state.ownedPortfolios[0] || undefined;
      try {
        const res = await this._apiJson('/onboarding/complete-core-flow', {
          method: 'POST',
          body: { unaided: Boolean(unaided), portfolio: pf },
        });
        this.state.coreFlowCount = Number(res.core_flow_completions || this.state.coreFlowCount + 1);
        this.setStatus('good', `Core walkthrough flow recorded (${this.state.coreFlowCount} completion(s)).`);
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Core flow recording failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async issueAgentCredential(agentName, requestedScopes, provider, model, ttlDays) {
      const safeScopes = sanitizeScopes(requestedScopes);
      try {
        const res = await this._apiJson('/agent-credentials', {
          method: 'POST',
          body: {
            agent_name: String(agentName || 'beta-agent').trim(),
            scopes: safeScopes,
            provider: provider || null,
            model: model || null,
            ttl_days: Number(ttlDays || 30),
          },
        });
        if (res && res.credential) {
          this.state.newAgentSecretPreview = res.credential;
          this.state.agentSecretRevealed = false;
          this.state.agentCredentials.unshift({
            cred_id: res.credential.cred_id,
            agent_name: res.credential.agent_name,
            provider: res.credential.provider,
            model: res.credential.model,
            scopes: res.credential.scopes,
            token_prefix: res.credential.token_prefix,
            revoked_at: null,
          });
        }
        this.setStatus('good', `Scoped agent credential '${res.credential ? res.credential.cred_id : ''}' issued (scopes: ${safeScopes.join(', ')}).`);
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Credential creation failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    toggleNewAgentSecretReveal() {
      if (!this.state.newAgentSecretPreview) return;
      this.state.agentSecretRevealed = !this.state.agentSecretRevealed;
      this.render();
    }

    async copyNewAgentSecret() {
      const preview = this.state.newAgentSecretPreview;
      if (!preview || !preview.token) {
        this.setStatus('error', 'No one-time agent token available to copy.');
        this.render();
        return false;
      }
      try {
        const ok = await this.copyToClipboard(preview.token);
        if (ok === false) {
          this.state.agentSecretRevealed = true;
          this.setStatus('info', 'Clipboard unavailable; revealed one-time agent token for manual copy.');
        } else {
          this.setStatus('good', `One-time agent token '${preview.cred_id}' copied to clipboard.`);
        }
      } catch (err) {
        this.state.agentSecretRevealed = true;
        this.setStatus('error', `Clipboard copy failed (${err.message}); token revealed for manual copy.`);
      }
      this.render();
      return true;
    }

    dismissNewAgentSecret() {
      this.state.newAgentSecretPreview = null;
      this.state.agentSecretRevealed = false;
      this.setStatus('info', 'One-time agent token cleared from panel memory.');
      this.render();
    }

    async revokeAgentCredential(credId) {
      try {
        const res = await this._apiJson(`/agent-credentials/${encodeURIComponent(credId)}/revoke`, {
          method: 'POST',
          body: { reason: 'panel_revoked' },
        });
        const target = this.state.agentCredentials.find((c) => c.cred_id === credId);
        if (target) {
          target.revoked_at = new Date().toISOString();
        }
        this.setStatus('good', `Credential '${credId}' revoked immediately.`);
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Credential revocation failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async exportMyData() {
      try {
        const bundle = await this._apiJson('/privacy/export', { method: 'GET' });
        this.state.exportBundle = bundle;
        if (this.onDownloadExport) {
          this.onDownloadExport(bundle);
        }
        this.setStatus('good', 'Secret-free user data bundle exported.');
        this.render();
        return bundle;
      } catch (err) {
        this.setStatus('error', `Export failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    async deleteMyAccount(confirmPhrase) {
      const phrase = String(confirmPhrase !== undefined ? confirmPhrase : this.state.deleteConfirmInput).trim();
      if (phrase !== 'DELETE MY DATA') {
        this.setStatus('error', "Confirmation phrase mismatch: type 'DELETE MY DATA' to cascade-delete your beta account.");
        this.render();
        return null;
      }
      try {
        const res = await this._apiJson('/privacy/account', { method: 'DELETE' });
        this.state.deleteReceipt = res;
        this.state.user = null;
        this.state.betaToken = '';
        this.state.csrfToken = '';
        this.state.ownedPortfolios = [];
        this.state.agentCredentials = [];
        this.state.newAgentSecretPreview = null;
        this.state.agentSecretRevealed = false;
        this.state.starterResult = null;
        this.state.exportBundle = null;
        this.state.deleteConfirmInput = '';
        this.setStatus('good', `Account & owned portfolios permanently deleted (reference: ${res.redacted_reference}).`);
        this.render();
        return res;
      } catch (err) {
        this.setStatus('error', `Account deletion failed: ${err.message}`);
        this.render();
        return null;
      }
    }

    _renderSafetyBanner() {
      const doc = this.doc;
      const banner = el(doc, 'div', { className: 'bo-safety-banner', role: 'note', 'aria-label': 'Paper-only safety notice' });
      const left = el(doc, 'div', null, 'CLOSED BETA SANDBOX: Paper-only trading simulation. Zero connection to live brokerage or real-money accounts.');
      const right = el(doc, 'span', { className: 'bo-safety-pill' }, 'PAPER-ONLY • REAL BROKER: FALSE');
      banner.appendChild(left);
      banner.appendChild(right);
      return banner;
    }

    _renderTabs() {
      const doc = this.doc;
      const nav = el(doc, 'div', { className: 'bo-tablist', role: 'tablist', 'aria-label': 'Beta onboarding sections' });
      TABS.forEach((tab, idx) => {
        const selected = this.state.activeTab === tab.id;
        const btn = el(doc, 'button', {
          type: 'button',
          className: 'bo-tab',
          role: 'tab',
          id: `bo-tab-${tab.id}`,
          'data-bo-tab': tab.id,
          'aria-selected': selected ? 'true' : 'false',
          tabindex: selected ? '0' : '-1',
        }, tab.label);
        btn.addEventListener('click', () => this.setTab(tab.id));
        btn.addEventListener('keydown', (ev) => {
          if (ev.key === 'ArrowRight') {
            this.setTab(TABS[(idx + 1) % TABS.length].id);
          } else if (ev.key === 'ArrowLeft') {
            this.setTab(TABS[(idx - 1 + TABS.length) % TABS.length].id);
          }
        });
        nav.appendChild(btn);
      });
      return nav;
    }

    _renderOnboardingTab() {
      const doc = this.doc;
      const wrap = el(doc, 'div', { className: 'bo-card', role: 'tabpanel', 'aria-labelledby': 'bo-tab-onboarding' });
      wrap.appendChild(el(doc, 'h3', { style: 'margin:0' }, 'Closed Beta Starter Onboarding Checklist'));

      const metrics = el(doc, 'div', { className: 'bo-grid' });
      const card1 = el(doc, 'div', { className: 'bo-kv' });
      card1.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Active Principal'));
      card1.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, this.state.user ? this.state.user.username : 'Not signed in'));
      metrics.appendChild(card1);

      const card2 = el(doc, 'div', { className: 'bo-kv' });
      card2.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Owned Paper Portfolios'));
      card2.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, this.state.ownedPortfolios.length ? this.state.ownedPortfolios.join(', ') : 'None yet'));
      metrics.appendChild(card2);

      const card3 = el(doc, 'div', { className: 'bo-kv' });
      card3.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Core Flows Recorded'));
      card3.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, String(this.state.coreFlowCount)));
      metrics.appendChild(card3);
      wrap.appendChild(metrics);

      const ackRow = el(doc, 'div', { className: 'bo-form-row' });
      const ackBtn = el(doc, 'button', {
        type: 'button',
        className: this.state.disclosuresAccepted ? 'bo-btn bo-btn-secondary' : 'bo-btn',
        'data-action': 'ack-disclosures',
        'aria-pressed': this.state.disclosuresAccepted ? 'true' : 'false',
      }, this.state.disclosuresAccepted ? 'Disclosures Acknowledged' : 'Step 1: Acknowledge Simulation Disclosures');
      ackBtn.addEventListener('click', () => this.acceptDisclosures(!this.state.disclosuresAccepted));
      ackRow.appendChild(ackBtn);

      const pfField = el(doc, 'div', { className: 'bo-field' });
      pfField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-starter-pf' }, 'Optional Starter Slug'));
      const pfInput = el(doc, 'input', {
        id: 'bo-starter-pf',
        className: 'bo-input',
        type: 'text',
        value: this.state.starterDraft.portfolio,
        placeholder: 'auto-assigned if empty',
        'data-input': 'starter-portfolio',
      });
      pfInput.addEventListener('input', (ev) => {
        this.state.starterDraft.portfolio = ev.target.value;
      });
      pfField.appendChild(pfInput);
      ackRow.appendChild(pfField);

      const provBtn = el(doc, 'button', {
        type: 'button',
        className: 'bo-btn',
        'data-action': 'provision-starter',
      }, 'Step 2: Provision Starter Paper Portfolio ($10,000)');
      provBtn.addEventListener('click', () => this.startOnboarding(pfInput.value));
      ackRow.appendChild(provBtn);

      const flowBtn = el(doc, 'button', {
        type: 'button',
        className: 'bo-btn bo-btn-secondary',
        'data-action': 'complete-core-flow',
      }, 'Step 3: Mark Core Flow Completed');
      flowBtn.addEventListener('click', () => this.completeCoreFlow(true));
      ackRow.appendChild(flowBtn);

      wrap.appendChild(ackRow);

      if (this.state.starterResult) {
        const sr = this.state.starterResult;
        const summary = el(doc, 'div', { className: 'bo-grid', 'data-section': 'starter-result' });
        const s1 = el(doc, 'div', { className: 'bo-kv' });
        s1.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Starter Portfolio / Mode'));
        s1.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, `${sr.portfolio} (${sr.mode})`));
        summary.appendChild(s1);

        const s2 = el(doc, 'div', { className: 'bo-kv' });
        s2.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Starter Journal Run & Decision'));
        s2.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, `${sr.starter_run_id || 'N/A'} / ${sr.starter_decision_id || 'N/A'}`));
        summary.appendChild(s2);

        const s3 = el(doc, 'div', { className: 'bo-kv' });
        s3.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, 'Simulated Paper Cash'));
        s3.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, `$${Number(sr.paper_cash_usd || 10000).toFixed(2)}`));
        summary.appendChild(s3);
        wrap.appendChild(summary);
      }

      return wrap;
    }

    _renderDisclosuresTab() {
      const doc = this.doc;
      const disc = this.state.disclosures || DEFAULT_DISCLOSURES;
      const wrap = el(doc, 'div', { className: 'bo-card', role: 'tabpanel', 'aria-labelledby': 'bo-tab-disclosures' });
      wrap.appendChild(el(doc, 'h3', { style: 'margin:0' }, 'Simulation Assumptions & Fail-Closed Diagnostics'));

      const assumptions = disc.simulation_assumptions || DEFAULT_DISCLOSURES.simulation_assumptions;
      const grid = el(doc, 'div', { className: 'bo-grid' });
      for (const [k, v] of Object.entries(assumptions)) {
        const box = el(doc, 'div', { className: 'bo-kv' });
        box.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, k));
        box.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, String(v)));
        grid.appendChild(box);
      }
      wrap.appendChild(grid);

      const states = Array.isArray(disc.degraded_and_fail_closed_states)
        ? disc.degraded_and_fail_closed_states
        : DEFAULT_DISCLOSURES.degraded_and_fail_closed_states;

      const list = el(doc, 'div', { className: 'bo-grid', 'data-section': 'diagnostic-states' });
      for (const item of states) {
        const card = el(doc, 'div', { className: 'bo-kv', 'data-diagnostic-code': item.code });
        const sevClass =
          item.severity === 'blocking'
            ? 'bo-badge bo-badge-blocking'
            : item.severity === 'warning'
              ? 'bo-badge bo-badge-warning'
              : 'bo-badge bo-badge-info';
        card.appendChild(el(doc, 'span', { className: sevClass }, `${item.code} (${item.severity})`));
        card.appendChild(el(doc, 'p', { style: 'margin:6px 0 4px;font-size:0.875rem' }, item.explanation));
        card.appendChild(el(doc, 'p', { style: 'margin:0;font-size:0.8125rem;color:#475569' }, `Action: ${item.recommended_action}`));
        list.appendChild(card);
      }
      wrap.appendChild(list);
      return wrap;
    }

    _renderSessionTab() {
      const doc = this.doc;
      const wrap = el(doc, 'div', { className: 'bo-card', role: 'tabpanel', 'aria-labelledby': 'bo-tab-session' });
      wrap.appendChild(el(doc, 'h3', { style: 'margin:0' }, 'Beta Session, Password Recovery & Scoped Agent Credentials'));

      if (!this.state.user) {
        const loginForm = el(doc, 'div', { className: 'bo-form-row', 'data-section': 'login-form' });
        const uField = el(doc, 'div', { className: 'bo-field' });
        uField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-login-user' }, 'Username'));
        const uIn = el(doc, 'input', { id: 'bo-login-user', className: 'bo-input', type: 'text', value: this.state.loginDraft.username, 'data-input': 'login-username' });
        uIn.addEventListener('input', (ev) => { this.state.loginDraft.username = ev.target.value; });
        uField.appendChild(uIn);

        const pField = el(doc, 'div', { className: 'bo-field' });
        pField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-login-pass' }, 'Password'));
        const pIn = el(doc, 'input', { id: 'bo-login-pass', className: 'bo-input', type: 'password', value: this.state.loginDraft.password, 'data-input': 'login-password' });
        pIn.addEventListener('input', (ev) => { this.state.loginDraft.password = ev.target.value; });
        pField.appendChild(pIn);

        const signBtn = el(doc, 'button', { type: 'button', className: 'bo-btn', 'data-action': 'login-submit' }, 'Sign In (Paper Beta)');
        signBtn.addEventListener('click', () => this.login(uIn.value, pIn.value));

        loginForm.appendChild(uField);
        loginForm.appendChild(pField);
        loginForm.appendChild(signBtn);
        wrap.appendChild(loginForm);

        const recForm = el(doc, 'div', { className: 'bo-form-row', 'data-section': 'recovery-form' });
        const ruField = el(doc, 'div', { className: 'bo-field' });
        ruField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-rec-user' }, 'Recovery Username'));
        const ruIn = el(doc, 'input', { id: 'bo-rec-user', className: 'bo-input', type: 'text', value: this.state.recoverDraft.username, 'data-input': 'recover-username' });
        ruIn.addEventListener('input', (ev) => { this.state.recoverDraft.username = ev.target.value; });
        ruField.appendChild(ruIn);

        const rtField = el(doc, 'div', { className: 'bo-field' });
        rtField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-rec-token' }, 'Single-Use Recovery Token'));
        const rtIn = el(doc, 'input', { id: 'bo-rec-token', className: 'bo-input', type: 'password', value: this.state.recoverDraft.recovery_token, 'data-input': 'recover-token' });
        rtIn.addEventListener('input', (ev) => { this.state.recoverDraft.recovery_token = ev.target.value; });
        rtField.appendChild(rtIn);

        const rnField = el(doc, 'div', { className: 'bo-field' });
        rnField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-rec-pass' }, 'New Password (>=10 chars)'));
        const rnIn = el(doc, 'input', { id: 'bo-rec-pass', className: 'bo-input', type: 'password', value: this.state.recoverDraft.new_password, 'data-input': 'recover-password' });
        rnIn.addEventListener('input', (ev) => { this.state.recoverDraft.new_password = ev.target.value; });
        rnField.appendChild(rnIn);

        const recBtn = el(doc, 'button', { type: 'button', className: 'bo-btn bo-btn-secondary', 'data-action': 'recover-submit' }, 'Redeem Recovery Token');
        recBtn.addEventListener('click', () => this.completeRecovery(ruIn.value, rtIn.value, rnIn.value));

        recForm.appendChild(ruField);
        recForm.appendChild(rtField);
        recForm.appendChild(rnField);
        recForm.appendChild(recBtn);
        wrap.appendChild(recForm);
      } else {
        const activeRow = el(doc, 'div', { className: 'bo-form-row' });
        activeRow.appendChild(el(doc, 'span', { className: 'bo-badge bo-badge-good' }, `Active User: ${this.state.user.username}`));
        const outBtn = el(doc, 'button', { type: 'button', className: 'bo-btn bo-btn-secondary', 'data-action': 'logout-submit' }, 'Sign Out');
        outBtn.addEventListener('click', () => this.logout());
        activeRow.appendChild(outBtn);
        wrap.appendChild(activeRow);

        const credRow = el(doc, 'div', { className: 'bo-form-row', 'data-section': 'agent-cred-form' });
        const nameField = el(doc, 'div', { className: 'bo-field' });
        nameField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-agent-name' }, 'Agent Name'));
        const nameIn = el(doc, 'input', { id: 'bo-agent-name', className: 'bo-input', type: 'text', value: this.state.credDraft.agent_name, 'data-input': 'agent-name' });
        nameIn.addEventListener('input', (ev) => { this.state.credDraft.agent_name = ev.target.value; });
        nameField.appendChild(nameIn);

        const scopeField = el(doc, 'div', { className: 'bo-field' });
        scopeField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-agent-scope' }, 'Scope Preset (Paper Only)'));
        const scopeSel = el(doc, 'select', { id: 'bo-agent-scope', className: 'bo-select', 'data-input': 'agent-scope' });
        for (const preset of [
          { val: 'agent_read', label: 'Read Only (agent_read)' },
          { val: 'agent_read,journal_write', label: 'Journal Writer (agent_read + journal_write)' },
          { val: 'agent_read,journal_write,paper_execute', label: 'Paper Executor (agent_read + journal_write + paper_execute)' },
        ]) {
          scopeSel.appendChild(el(doc, 'option', { value: preset.val }, preset.label));
        }
        scopeField.appendChild(scopeSel);

        const issueBtn = el(doc, 'button', { type: 'button', className: 'bo-btn', 'data-action': 'issue-agent-cred' }, 'Issue Scoped Agent Token');
        issueBtn.addEventListener('click', () => {
          const scopes = String(scopeSel.value || 'agent_read').split(',');
          this.issueAgentCredential(nameIn.value, scopes, this.state.credDraft.provider, this.state.credDraft.model, this.state.credDraft.ttl_days);
        });

        credRow.appendChild(nameField);
        credRow.appendChild(scopeField);
        credRow.appendChild(issueBtn);
        wrap.appendChild(credRow);

        if (this.state.newAgentSecretPreview) {
          const preview = this.state.newAgentSecretPreview;
          const hasSecret = Boolean(preview.token);
          const note = el(doc, 'div', { className: 'bo-status bo-status-info', 'data-section': 'new-agent-token' });
          note.appendChild(el(doc, 'strong', null, 'One-time agent token issued (copy now — server stores hash only): '));
          note.appendChild(el(doc, 'span', null, `${preview.cred_id} (${preview.token_prefix || ''}) `));
          const tokenDisplay = !hasSecret
            ? '(unavailable)'
            : (this.state.agentSecretRevealed ? preview.token : '•••••••••••••••• (hidden — click Reveal or Copy)');
          note.appendChild(el(doc, 'code', { 'data-agent-token-value': 'true' }, tokenDisplay));

          const actions = el(doc, 'div', { className: 'bo-form-row', style: 'margin-top:6px;' });
          const revealBtn = el(doc, 'button', {
            type: 'button',
            className: 'bo-btn bo-btn-secondary',
            'data-action': 'toggle-agent-token-reveal',
          }, this.state.agentSecretRevealed ? 'Hide Token' : 'Reveal Token');
          revealBtn.addEventListener('click', () => this.toggleNewAgentSecretReveal());

          const copyBtn = el(doc, 'button', {
            type: 'button',
            className: 'bo-btn',
            'data-action': 'copy-agent-token',
          }, 'Copy Token');
          copyBtn.addEventListener('click', () => this.copyNewAgentSecret());

          const dismissBtn = el(doc, 'button', {
            type: 'button',
            className: 'bo-btn bo-btn-secondary',
            'data-action': 'dismiss-agent-token',
          }, 'Dismiss');
          dismissBtn.addEventListener('click', () => this.dismissNewAgentSecret());

          actions.appendChild(revealBtn);
          actions.appendChild(copyBtn);
          actions.appendChild(dismissBtn);
          note.appendChild(actions);
          wrap.appendChild(note);
        }

        if (this.state.agentCredentials.length > 0) {
          const credList = el(doc, 'div', { className: 'bo-grid', 'data-section': 'agent-cred-list' });
          for (const c of this.state.agentCredentials) {
            const box = el(doc, 'div', { className: 'bo-kv' });
            box.appendChild(el(doc, 'span', { className: 'bo-kv-label' }, `${c.agent_name} • ${(c.scopes || []).join(', ')}`));
            box.appendChild(el(doc, 'span', { className: 'bo-kv-value' }, c.revoked_at ? `${c.cred_id} (REVOKED)` : `${c.cred_id} (ACTIVE)`));
            if (!c.revoked_at) {
              const revBtn = el(doc, 'button', {
                type: 'button',
                className: 'bo-btn bo-btn-danger',
                'data-revoke-cred': c.cred_id,
              }, 'Revoke');
              revBtn.addEventListener('click', () => this.revokeAgentCredential(c.cred_id));
              box.appendChild(revBtn);
            }
            credList.appendChild(box);
          }
          wrap.appendChild(credList);
        }
      }

      return wrap;
    }

    _renderPrivacyTab() {
      const doc = this.doc;
      const wrap = el(doc, 'div', { className: 'bo-card', role: 'tabpanel', 'aria-labelledby': 'bo-tab-privacy' });
      wrap.appendChild(el(doc, 'h3', { style: 'margin:0' }, 'Self-Service Privacy Export & Atomic Account Deletion'));

      const expRow = el(doc, 'div', { className: 'bo-form-row' });
      const expBtn = el(doc, 'button', { type: 'button', className: 'bo-btn', 'data-action': 'export-my-data' }, 'Export My Data (JSON)');
      expBtn.addEventListener('click', () => this.exportMyData());
      expRow.appendChild(expBtn);
      wrap.appendChild(expRow);

      if (this.state.exportBundle) {
        const pre = el(doc, 'pre', { className: 'bo-pre', 'data-section': 'export-preview' }, JSON.stringify(this.state.exportBundle, null, 2));
        wrap.appendChild(pre);
      }

      const delRow = el(doc, 'div', { className: 'bo-form-row', 'data-section': 'delete-account-section' });
      const confirmField = el(doc, 'div', { className: 'bo-field' });
      confirmField.appendChild(el(doc, 'label', { className: 'bo-label', for: 'bo-delete-confirm' }, "Type 'DELETE MY DATA' to permanently purge account & owned paper ledgers"));
      const confirmIn = el(doc, 'input', {
        id: 'bo-delete-confirm',
        className: 'bo-input',
        type: 'text',
        value: this.state.deleteConfirmInput,
        placeholder: 'DELETE MY DATA',
        'data-input': 'delete-confirm',
      });
      confirmIn.addEventListener('input', (ev) => {
        this.state.deleteConfirmInput = ev.target.value;
      });
      confirmField.appendChild(confirmIn);

      const delBtn = el(doc, 'button', {
        type: 'button',
        className: 'bo-btn bo-btn-danger',
        'data-action': 'delete-my-account',
      }, 'Delete My Beta Account & Data');
      delBtn.addEventListener('click', () => this.deleteMyAccount(confirmIn.value));

      delRow.appendChild(confirmField);
      delRow.appendChild(delBtn);
      wrap.appendChild(delRow);

      if (this.state.deleteReceipt) {
        wrap.appendChild(
          el(
            doc,
            'div',
            { className: 'bo-status bo-status-good', 'data-section': 'delete-receipt' },
            `Deleted: ref=${this.state.deleteReceipt.redacted_reference}, portfolios_purged=${this.state.deleteReceipt.portfolios_purged}`
          )
        );
      }

      return wrap;
    }

    render() {
      const doc = this.doc;
      this.container.textContent = '';

      const panel = el(doc, 'section', { className: 'bo-panel', 'aria-label': 'Closed Beta Onboarding & Privacy Controls' });
      panel.appendChild(this._renderSafetyBanner());

      const header = el(doc, 'div', { className: 'bo-header' });
      header.appendChild(el(doc, 'h2', { className: 'bo-title' }, 'Webool / MetaMuse Closed Beta Workspace'));
      header.appendChild(el(doc, 'span', { className: 'bo-badge bo-badge-info' }, 'ISOLATED MULTI-TENANT PAPER'));
      panel.appendChild(header);

      const statusCls =
        this.state.statusKind === 'error'
          ? 'bo-status bo-status-error'
          : this.state.statusKind === 'good'
            ? 'bo-status bo-status-good'
            : 'bo-status bo-status-info';
      panel.appendChild(el(doc, 'div', { className: statusCls, role: 'status', 'aria-live': 'polite' }, this.state.statusMessage));

      panel.appendChild(this._renderTabs());

      if (this.state.activeTab === 'onboarding') {
        panel.appendChild(this._renderOnboardingTab());
      } else if (this.state.activeTab === 'disclosures') {
        panel.appendChild(this._renderDisclosuresTab());
      } else if (this.state.activeTab === 'session') {
        panel.appendChild(this._renderSessionTab());
      } else if (this.state.activeTab === 'privacy') {
        panel.appendChild(this._renderPrivacyTab());
      }

      this.container.appendChild(panel);
    }
  }

  const exported = {
    BetaOnboardingPanel,
    DEFAULT_DISCLOSURES,
    ALLOWED_BETA_SCOPES,
    sanitizeScopes,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = exported;
  } else {
    root.BetaOnboardingPanel = BetaOnboardingPanel;
    root.BETA_DEFAULT_DISCLOSURES = DEFAULT_DISCLOSURES;
  }
})(typeof window !== 'undefined' ? window : globalThis);
