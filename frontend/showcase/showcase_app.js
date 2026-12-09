'use strict';

(function (root) {
  const WORKFLOW_STEPS = [
    { id: 'run', label: '1. Scheduled Run' },
    { id: 'decision', label: '2. Decision Journal' },
    { id: 'order', label: '3. Paper Order' },
    { id: 'audit', label: '4. Sub-Ledger & Audit' },
    { id: 'briefing', label: '5. Daily Briefing' },
  ];

  function sanitizeExternalUrl(raw) {
    if (typeof raw !== 'string') return null;
    const trimmed = raw.trim();
    if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return null;
    if (trimmed.startsWith('#')) {
      if (trimmed === '#') return '#';
      return /\s/.test(trimmed) ? null : trimmed;
    }
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol === 'https:') {
        if (!parsed.hostname || parsed.username || parsed.password) return null;
        return trimmed;
      }
      if (parsed.protocol === 'mailto:') {
        if (!parsed.pathname) return null;
        return trimmed;
      }
      return null;
    } catch (_err) {
      return null;
    }
  }

  function formatUsd(val) {
    if (typeof val !== 'number' || !Number.isFinite(val)) return 'N/A';
    const sign = val < 0 ? '-' : '';
    return sign + '$' + Math.abs(val).toFixed(2);
  }

  function badgeClassForScenario(sc) {
    const badge = String(sc.category_badge || '').toUpperCase();
    if (badge.includes('FILLED') && !badge.includes('UNVERIFIABLE')) return 'badge badge-good';
    if (badge.includes('FAIL-CLOSED') || badge.includes('ERROR') || badge.includes('REJECTED') || badge.includes('OVERDRAFT')) {
      return 'badge badge-bad';
    }
    if (badge.includes('MISSED') || badge.includes('CLOSED') || badge.includes('STALE')) {
      return 'badge badge-warn';
    }
    return 'badge badge-info';
  }

  function el(doc, tag, attrs, text) {
    const node = doc.createElement(tag);
    if (attrs && typeof attrs === 'object') {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        if (k === 'className') {
          node.className = String(v);
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  class ShowcaseApp {
    constructor(container, options = {}) {
      if (!container) {
        throw new Error('ShowcaseApp requires a container element');
      }
      const catalog = options.catalog || root.SHOWCASE_CATALOG;
      const storySteps = options.storySteps || root.SHOWCASE_STORY_STEPS;
      if (!catalog || !Array.isArray(catalog.scenarios) || catalog.scenarios.length === 0) {
        throw new Error('ShowcaseApp requires non-empty catalog scenarios');
      }
      if (!Array.isArray(storySteps) || storySteps.length === 0) {
        throw new Error('ShowcaseApp requires storySteps');
      }

      this.doc = options.document || (typeof document !== 'undefined' ? document : null);
      if (!this.doc) {
        throw new Error('ShowcaseApp requires a document object');
      }

      this.container = container;
      this.catalog = catalog;
      this.storySteps = storySteps;
      this.state = {
        scenarioIndex: 0,
        workflowStepIndex: 0,
        storyStepIndex: 0,
        resetCount: 0,
        lastResetMessage: '',
        feedbackDraft: {
          persona: 'quant_practitioner',
          use_case: '',
          confusion: '',
          return_likelihood: '4',
          requested_capabilities: '',
        },
        feedbackPreviewJson: null,
      };
      this.render();
    }

    getCurrentScenario() {
      return this.catalog.scenarios[this.state.scenarioIndex] || this.catalog.scenarios[0];
    }

    selectScenarioById(scenarioId) {
      const idx = this.catalog.scenarios.findIndex((s) => s.scenario_id === scenarioId);
      if (idx >= 0) {
        this.state.scenarioIndex = idx;
        this.render();
      }
    }

    selectScenarioIndex(idx) {
      if (idx >= 0 && idx < this.catalog.scenarios.length) {
        this.state.scenarioIndex = idx;
        this.render();
      }
    }

    selectWorkflowStep(idx, options = {}) {
      if (idx >= 0 && idx < WORKFLOW_STEPS.length) {
        this.state.workflowStepIndex = idx;
        const focusTarget = options && options.focusActiveTab
          ? { attr: 'data-workflow-step', value: WORKFLOW_STEPS[idx].id }
          : null;
        this.render({ focusTarget });
      }
    }

    selectStoryStep(idx, options = {}) {
      if (idx >= 0 && idx < this.storySteps.length) {
        this.state.storyStepIndex = idx;
        const step = this.storySteps[idx];
        const linkedIdx = this.catalog.scenarios.findIndex((s) => s.scenario_id === step.scenario_id);
        if (linkedIdx >= 0) {
          this.state.scenarioIndex = linkedIdx;
        }
        const focusTarget = options && options.focusActivePill
          ? { attr: 'data-story-step', value: String(idx) }
          : null;
        this.render({ focusTarget });
      }
    }

    stepStory(delta, options = {}) {
      const next = this.state.storyStepIndex + delta;
      if (next >= 0 && next < this.storySteps.length) {
        this.selectStoryStep(next, options);
      }
    }

    resetState() {
      this.state.scenarioIndex = 0;
      this.state.workflowStepIndex = 0;
      this.state.storyStepIndex = 0;
      this.state.resetCount += 1;
      this.state.lastResetMessage = `Demo state reset cleanly to Step 1 / Scenario 1 (resets: ${this.state.resetCount}). Zero network calls made.`;
      this.state.feedbackDraft = {
        persona: 'quant_practitioner',
        use_case: '',
        confusion: '',
        return_likelihood: '4',
        requested_capabilities: '',
      };
      this.state.feedbackPreviewJson = null;
      this.render();
    }

    submitMockFeedback(draftOverride) {
      if (draftOverride && typeof draftOverride === 'object') {
        this.state.feedbackDraft = {
          persona: String(draftOverride.persona || 'quant_practitioner'),
          use_case: String(draftOverride.use_case || ''),
          confusion: String(draftOverride.confusion || ''),
          return_likelihood: String(draftOverride.return_likelihood || '4'),
          requested_capabilities: String(draftOverride.requested_capabilities || ''),
        };
      }
      const preview = {
        status: 'INERT_LOCAL_PREVIEW_ONLY',
        network_submitted: false,
        category_b_note: 'No data leaves your browser during Phase 4 local showcase staging.',
        captured_at_client_iso: '2026-11-13T00:00:00Z (simulated)',
        record: {
          persona: this.state.feedbackDraft.persona,
          intended_use_case: this.state.feedbackDraft.use_case || '(none entered)',
          points_of_confusion: this.state.feedbackDraft.confusion || '(none entered)',
          return_likelihood_1_to_5: Number(this.state.feedbackDraft.return_likelihood) || 4,
          requested_beta_capabilities: this.state.feedbackDraft.requested_capabilities || '(none entered)',
        },
      };
      this.state.feedbackPreviewJson = JSON.stringify(preview, null, 2);
      this.render();
    }

    _isFocusableNode(node) {
      if (!node) return false;
      if (node.disabled === true) return false;
      if (typeof node.hasAttribute === 'function' && node.hasAttribute('disabled')) return false;
      if (node.attributes && node.attributes.disabled !== undefined) return false;
      return typeof node.focus === 'function';
    }

    _isContainedInContainer(target) {
      if (!target) return false;
      if (typeof this.container.contains === 'function') {
        return this.container.contains(target);
      }
      let cur = target;
      while (cur) {
        if (cur === this.container) return true;
        cur = cur.parentNode || null;
      }
      return false;
    }

    _findFirstMatching(predicate, node = this.container) {
      if (!node) return null;
      if (node !== this.container && predicate(node)) return node;
      const children = node.children || [];
      for (let i = 0; i < children.length; i += 1) {
        const found = this._findFirstMatching(predicate, children[i]);
        if (found) return found;
      }
      return null;
    }

    _attr(node, name) {
      if (!node) return null;
      if (typeof node.getAttribute === 'function') return node.getAttribute(name);
      if (node.attributes && Object.prototype.hasOwnProperty.call(node.attributes, name)) {
        return node.attributes[name];
      }
      return null;
    }

    _captureFocusDescriptor(focusTarget) {
      if (focusTarget && typeof focusTarget === 'object') {
        return focusTarget;
      }
      const active = this.doc && this.doc.activeElement ? this.doc.activeElement : null;
      if (!active || !this._isContainedInContainer(active)) {
        return null;
      }
      const wfStep = this._attr(active, 'data-workflow-step');
      if (wfStep !== null && wfStep !== undefined) {
        return { attr: 'data-workflow-step', value: String(wfStep) };
      }
      const storyStep = this._attr(active, 'data-story-step');
      if (storyStep !== null && storyStep !== undefined) {
        return { attr: 'data-story-step', value: String(storyStep) };
      }
      const scenarioId = this._attr(active, 'data-scenario-id');
      if (scenarioId !== null && scenarioId !== undefined) {
        return { attr: 'data-scenario-id', value: String(scenarioId) };
      }
      const action = this._attr(active, 'data-action');
      if (action !== null && action !== undefined) {
        let fallback = null;
        if (action === 'stepper-next') {
          fallback = { attr: 'data-action', value: 'stepper-prev' };
        } else if (action === 'stepper-prev') {
          fallback = { attr: 'data-action', value: 'stepper-next' };
        }
        return {
          attr: 'data-action',
          value: String(action),
          fallback,
          secondaryFallback: { attr: 'data-story-step', value: String(this.state.storyStepIndex) },
        };
      }
      const id = active.id || this._attr(active, 'id');
      if (id) {
        return {
          attr: 'id',
          value: String(id),
          selectionStart: typeof active.selectionStart === 'number' ? active.selectionStart : null,
          selectionEnd: typeof active.selectionEnd === 'number' ? active.selectionEnd : null,
        };
      }
      return null;
    }

    _restoreFocusDescriptor(desc) {
      if (!desc) return;
      const candidates = [desc];
      if (desc.fallback) candidates.push(desc.fallback);
      if (desc.secondaryFallback) candidates.push(desc.secondaryFallback);

      for (const cand of candidates) {
        const target = this._findFirstMatching((node) => this._attr(node, cand.attr) === cand.value);
        if (target && this._isFocusableNode(target)) {
          target.focus();
          if (
            typeof desc.selectionStart === 'number' &&
            typeof target.setSelectionRange === 'function'
          ) {
            try {
              target.setSelectionRange(desc.selectionStart, desc.selectionEnd ?? desc.selectionStart);
            } catch (_err) {
              // Ignore controls that do not support text selection ranges.
            }
          }
          return;
        }
      }
    }

    _clearContainer() {
      while (this.container.children && this.container.children.length > 0) {
        this.container.removeChild(this.container.children[this.container.children.length - 1]);
      }
      if ('textContent' in this.container && this.container.children.length === 0) {
        this.container.textContent = '';
      }
    }

    _kv(label, value) {
      const box = el(this.doc, 'div', { className: 'kv-chip' });
      box.appendChild(el(this.doc, 'span', { className: 'label' }, label));
      box.appendChild(el(this.doc, 'span', { className: 'val' }, value === null || value === undefined ? 'null' : String(value)));
      return box;
    }

    _renderHero() {
      const d = this.doc;
      const card = el(d, 'section', { className: 'card hero', 'data-section': 'hero' });
      const top = el(d, 'div', { className: 'hero-top' });
      const left = el(d, 'div');

      const chipRow = el(d, 'div', { className: 'brand-chip-row' });
      chipRow.appendChild(el(d, 'span', { className: 'badge badge-sim' }, this.catalog.synthetic_label));
      chipRow.appendChild(el(d, 'span', { className: 'badge badge-info' }, 'mode: ' + this.catalog.mode + ' only'));
      chipRow.appendChild(el(d, 'span', { className: 'badge' }, 'Category B Placeholder Brand'));
      left.appendChild(chipRow);

      left.appendChild(el(d, 'h1', null, 'MetaMuse Synthetic Showcase (Demo)'));
      left.appendChild(
        el(
          d,
          'p',
          { className: 'muted' },
          'Bridging discretionary market research with disciplined, audit-verifiable execution. Inspect 9 deterministic synthetic scenarios across Run -> Decision -> Paper Order -> Sub-Ledger Audit -> Daily Briefing with zero backend calls.'
        )
      );

      const resetWrap = el(d, 'div');
      const resetBtn = el(d, 'button', {
        type: 'button',
        className: 'btn btn-reset',
        'data-action': 'reset-demo',
      }, 'Reset Demo');
      resetBtn.addEventListener('click', () => this.resetState());
      resetWrap.appendChild(resetBtn);

      top.appendChild(left);
      top.appendChild(resetWrap);
      card.appendChild(top);

      if (this.state.lastResetMessage) {
        card.appendChild(el(d, 'div', { className: 'callout callout-good', 'data-role': 'reset-status' }, this.state.lastResetMessage));
      }

      card.appendChild(
        el(
          d,
          'div',
          { className: 'disclaimer-box' },
          'NOT FINANCIAL ADVICE · PAPER-ONLY SYNTHETIC SIMULATION: No live broker connection, no guaranteed returns, zero real client capital, and zero private backend API routes.'
        )
      );

      // Simulation Assumptions strip
      const ass = this.catalog.simulation_assumptions;
      const assGrid = el(d, 'div', { className: 'assumptions-grid' });
      assGrid.appendChild(this._kv('Fee Model', `$${ass.min_fee_usd.toFixed(2)} min ($${ass.fee_per_share_usd}/sh)`));
      assGrid.appendChild(this._kv('Slippage Model', `${ass.half_spread_bps} bps half-spread + ${ass.impact_bps_per_1000_sh} bp/1k sh`));
      assGrid.appendChild(this._kv('Fat-Finger Band', `<= ${ass.price_band_max_pct.toFixed(1)}% vs market`));
      assGrid.appendChild(this._kv('Timezones Shown', ass.timezone_display));
      assGrid.appendChild(this._kv('Catalog Generated', `${this.catalog.generated_at_et} / ${this.catalog.generated_at_utc}`));
      card.appendChild(assGrid);

      // Architecture truth card
      const arch = el(d, 'div', { className: 'arch-grid' });
      const role1 = el(d, 'div', { className: 'arch-item' });
      role1.appendChild(el(d, 'h3', null, 'MetaMuse (Operational Agent)'));
      role1.appendChild(el(d, 'p', { className: 'muted' }, 'Runs scheduled research, writes idempotent journal decisions, and submits strictly bounded paper orders (mode=paper only).'));

      const role2 = el(d, 'div', { className: 'arch-item' });
      role2.appendChild(el(d, 'h3', null, 'Codex / Lead Verification'));
      role2.appendChild(el(d, 'p', { className: 'muted' }, 'Independently audits accounting invariants, schema parity, proof formats, and network isolation before owner sign-off.'));

      const role3 = el(d, 'div', { className: 'arch-item' });
      role3.appendChild(el(d, 'h3', null, 'Implementation Workers & Scope'));
      role3.appendChild(el(d, 'p', { className: 'muted' }, 'Build bounded static & backend modules. Neutral Agent Positions Stage 1 is a separate backend compatibility layer—not deployed in this static air-gapped UI.'));

      arch.appendChild(role1);
      arch.appendChild(role2);
      arch.appendChild(role3);
      card.appendChild(arch);

      return card;
    }

    _renderStepper() {
      const d = this.doc;
      const card = el(d, 'section', { className: 'card', 'data-section': 'stepper' });
      const header = el(d, 'div', { className: 'stepper-header' });
      const hLeft = el(d, 'div');
      hLeft.appendChild(el(d, 'h2', null, '60-120s Build Story Walkthrough (Interactive Stepper)'));
      hLeft.appendChild(
        el(
          d,
          'p',
          { className: 'muted' },
          'Highlight reel anchored in the 9 synthetic catalog fixtures below (initial explorer opens on Scenario 01 baseline; selecting any story step or Next Step jumps the 9-Scenario Explorer to that step\'s linked fixture). Every frame stays 100% local & simulated.'
        )
      );
      header.appendChild(hLeft);
      header.appendChild(el(d, 'span', { className: 'badge badge-sim' }, 'SIMULATED / SYNTHETIC'));
      card.appendChild(header);

      const pills = el(d, 'div', { className: 'stepper-pills', role: 'tablist', 'aria-label': 'Build story stepper' });
      this.storySteps.forEach((step, idx) => {
        const active = idx === this.state.storyStepIndex;
        const btn = el(
          d,
          'button',
          {
            type: 'button',
            id: 'story-tab-' + idx,
            role: 'tab',
            className: 'stepper-pill' + (active ? ' active' : ''),
            tabindex: active ? '0' : '-1',
            'aria-selected': active ? 'true' : 'false',
            'aria-controls': 'story-tabpanel',
            'data-story-step': idx,
          },
          `${step.step_number}. ${step.duration_label}`
        );
        btn.addEventListener('click', () => this.selectStoryStep(idx, { focusActivePill: true }));
        btn.addEventListener('keydown', (ev) => {
          if (ev.key === 'ArrowRight') {
            ev.preventDefault();
            this.selectStoryStep((idx + 1) % this.storySteps.length, { focusActivePill: true });
          } else if (ev.key === 'ArrowLeft') {
            ev.preventDefault();
            this.selectStoryStep((idx - 1 + this.storySteps.length) % this.storySteps.length, { focusActivePill: true });
          } else if (ev.key === 'Home') {
            ev.preventDefault();
            this.selectStoryStep(0, { focusActivePill: true });
          } else if (ev.key === 'End') {
            ev.preventDefault();
            this.selectStoryStep(this.storySteps.length - 1, { focusActivePill: true });
          }
        });
        pills.appendChild(btn);
      });
      card.appendChild(pills);

      const activeStep = this.storySteps[this.state.storyStepIndex];
      const body = el(d, 'div', {
        id: 'story-tabpanel',
        className: 'stepper-body',
        role: 'tabpanel',
        'aria-labelledby': 'story-tab-' + this.state.storyStepIndex,
        'data-role': 'stepper-body',
      });
      const topLine = el(d, 'div', { className: 'brand-chip-row' });
      topLine.appendChild(el(d, 'span', { className: 'badge badge-info' }, activeStep.step_label));
      topLine.appendChild(el(d, 'span', { className: 'badge badge-sim' }, activeStep.synthetic_tag));
      topLine.appendChild(el(d, 'span', { className: 'badge mono' }, 'Scenario: ' + activeStep.scenario_id));
      body.appendChild(topLine);

      body.appendChild(el(d, 'h3', null, activeStep.title));
      body.appendChild(el(d, 'p', null, activeStep.summary));

      const highlights = el(d, 'div', { className: 'brand-chip-row' });
      for (const h of activeStep.highlight_fields) {
        highlights.appendChild(el(d, 'span', { className: 'badge mono' }, h));
      }
      body.appendChild(highlights);

      const controls = el(d, 'div', { className: 'stepper-controls' });
      const prevBtn = el(d, 'button', {
        type: 'button',
        className: 'btn',
        'data-action': 'stepper-prev',
        disabled: this.state.storyStepIndex === 0 ? 'disabled' : null,
      }, 'Previous Step');
      prevBtn.addEventListener('click', () => this.stepStory(-1));

      const progress = el(
        d,
        'span',
        { className: 'mono muted', 'data-role': 'stepper-progress' },
        `Story Step ${activeStep.step_number} of ${this.storySteps.length} (${activeStep.duration_label})`
      );

      const nextBtn = el(d, 'button', {
        type: 'button',
        className: 'btn btn-primary',
        'data-action': 'stepper-next',
        disabled: this.state.storyStepIndex >= this.storySteps.length - 1 ? 'disabled' : null,
      }, 'Next Step');
      nextBtn.addEventListener('click', () => this.stepStory(1));

      controls.appendChild(prevBtn);
      controls.appendChild(progress);
      controls.appendChild(nextBtn);
      body.appendChild(controls);
      card.appendChild(body);
      return card;
    }

    _renderScenarioSelector() {
      const d = this.doc;
      const card = el(d, 'section', { className: 'card', 'data-section': 'scenarios' });
      card.appendChild(el(d, 'h2', null, '9-Scenario Synthetic Fixture Explorer (Zero Real Tickers)'));
      card.appendChild(
        el(
          d,
          'p',
          { className: 'muted' },
          'Select any synthetic scenario below to inspect its complete 5-stage audit trail across purely fictitious tickers.'
        )
      );

      const grid = el(d, 'div', { className: 'scenario-grid' });
      this.catalog.scenarios.forEach((sc, idx) => {
        const active = idx === this.state.scenarioIndex;
        const btn = el(d, 'button', {
          type: 'button',
          className: 'scenario-btn' + (active ? ' active' : ''),
          'aria-pressed': active ? 'true' : 'false',
          'data-scenario-id': sc.scenario_id,
        });
        const top = el(d, 'div', { className: 'scenario-btn-top' });
        top.appendChild(el(d, 'span', { className: 'mono' }, `${sc.order_index}. ${sc.synthetic_ticker}`));
        top.appendChild(el(d, 'span', { className: badgeClassForScenario(sc) }, sc.category_badge));
        btn.appendChild(top);
        btn.appendChild(el(d, 'strong', null, sc.title));
        btn.appendChild(el(d, 'span', { className: 'muted' }, sc.portfolio));
        btn.addEventListener('click', () => this.selectScenarioIndex(idx));
        grid.appendChild(btn);
      });
      card.appendChild(grid);
      return card;
    }

    _renderWorkflowExplorer() {
      const d = this.doc;
      const sc = this.getCurrentScenario();
      const card = el(d, 'section', { className: 'card', 'data-section': 'workflow' });

      const top = el(d, 'div', { className: 'hero-top' });
      const titleBox = el(d, 'div');
      titleBox.appendChild(el(d, 'h2', null, `${sc.title} (${sc.synthetic_ticker})`));
      titleBox.appendChild(el(d, 'p', { className: 'muted' }, sc.summary_tagline));
      top.appendChild(titleBox);
      top.appendChild(el(d, 'span', { className: badgeClassForScenario(sc) }, `SIMULATED · ${sc.category_badge}`));
      card.appendChild(top);

      const tabs = el(d, 'div', { className: 'step-tabs', role: 'tablist', 'aria-label': 'Workflow steps' });
      WORKFLOW_STEPS.forEach((step, idx) => {
        const active = idx === this.state.workflowStepIndex;
        const tab = el(d, 'button', {
          type: 'button',
          id: 'workflow-tab-' + step.id,
          role: 'tab',
          className: 'step-tab' + (active ? ' active' : ''),
          tabindex: active ? '0' : '-1',
          'aria-selected': active ? 'true' : 'false',
          'aria-controls': 'workflow-tabpanel',
          'data-workflow-step': step.id,
        }, step.label);
        tab.addEventListener('click', () => this.selectWorkflowStep(idx, { focusActiveTab: true }));
        tab.addEventListener('keydown', (ev) => {
          if (ev.key === 'ArrowRight') {
            ev.preventDefault();
            this.selectWorkflowStep((idx + 1) % WORKFLOW_STEPS.length, { focusActiveTab: true });
          } else if (ev.key === 'ArrowLeft') {
            ev.preventDefault();
            this.selectWorkflowStep((idx - 1 + WORKFLOW_STEPS.length) % WORKFLOW_STEPS.length, { focusActiveTab: true });
          } else if (ev.key === 'Home') {
            ev.preventDefault();
            this.selectWorkflowStep(0, { focusActiveTab: true });
          } else if (ev.key === 'End') {
            ev.preventDefault();
            this.selectWorkflowStep(WORKFLOW_STEPS.length - 1, { focusActiveTab: true });
          }
        });
        tabs.appendChild(tab);
      });
      card.appendChild(tabs);

      const activeStepId = WORKFLOW_STEPS[this.state.workflowStepIndex].id;
      const panel = el(d, 'div', {
        id: 'workflow-tabpanel',
        className: 'detail-panel',
        role: 'tabpanel',
        'aria-labelledby': 'workflow-tab-' + activeStepId,
        'data-role': 'workflow-panel',
      });

      if (activeStepId === 'run') {
        const r = sc.research_run;
        const g = el(d, 'div', { className: 'detail-grid' });
        g.appendChild(this._kv('Run Outcome', r.outcome));
        g.appendChild(this._kv('Journal DB Status', r.journal_status || 'NONE (unobserved)'));
        g.appendChild(this._kv('Expected / Observed', `${r.expected_by_calendar} / ${r.observed}`));
        g.appendChild(this._kv('Market Session', r.market_session));
        g.appendChild(this._kv('Stale / Quote Age', `${r.is_stale} (${r.quote_age_seconds !== null ? r.quote_age_seconds + 's' : 'N/A'})`));
        g.appendChild(this._kv('Scheduled (ET)', r.scheduled_at_et));
        g.appendChild(this._kv('Scheduled (UTC)', r.scheduled_at_utc));
        g.appendChild(this._kv('Strategy / Rule', `${r.strategy_version} / ${r.rule_version}`));
        panel.appendChild(g);
        if (r.summary) {
          panel.appendChild(el(d, 'p', null, r.summary));
        }
        if (r.error_summary) {
          panel.appendChild(el(d, 'div', { className: 'callout callout-bad' }, `[${r.error_code}] ${r.error_summary}`));
        } else if (r.outcome === 'MISSED') {
          panel.appendChild(el(d, 'div', { className: 'callout callout-warn' }, 'MISSED RUN: Market was OPEN and scheduled run was expected by calendar, but zero DB run row was observed.'));
        } else if (r.is_stale || r.market_session === 'CLOSED') {
          panel.appendChild(el(d, 'div', { className: 'callout callout-warn' }, 'STALE / CLOSED GUARD: Execution suppressed cleanly due to closed market session and stale synthetic quote.'));
        }
      } else if (activeStepId === 'decision') {
        const dec = sc.decision_journal;
        const g = el(d, 'div', { className: 'detail-grid' });
        g.appendChild(this._kv('Journal Row Written', String(dec.present)));
        g.appendChild(this._kv('Schema Action', dec.action || 'null'));
        g.appendChild(this._kv('Display Label', dec.display_action_label));
        g.appendChild(this._kv('Synthetic Ticker', dec.ticker || 'null'));
        g.appendChild(this._kv('Rule Version', dec.rule_version || 'null'));
        g.appendChild(this._kv('Order Ref', dec.order_ref || 'null'));
        g.appendChild(this._kv('Source TS (UTC)', dec.source_ts_utc || 'null'));
        g.appendChild(this._kv('Observed TS (UTC)', dec.observed_ts_utc || 'null'));
        panel.appendChild(g);
        panel.appendChild(el(d, 'p', null, dec.thesis));

        const srcBox = el(d, 'div');
        srcBox.appendChild(el(d, 'strong', null, 'Source URLs (Validated https-only): '));
        if (Array.isArray(dec.source_urls) && dec.source_urls.length > 0) {
          dec.source_urls.forEach((rawUrl) => {
            const safe = sanitizeExternalUrl(rawUrl);
            if (safe) {
              const link = el(d, 'a', { href: safe, rel: 'noopener noreferrer', target: '_blank' }, safe);
              srcBox.appendChild(link);
            } else {
              srcBox.appendChild(el(d, 'span', { className: 'badge badge-bad' }, 'Blocked unsafe source URL'));
            }
            srcBox.appendChild(el(d, 'span', null, ' '));
          });
        } else {
          srcBox.appendChild(el(d, 'span', { className: 'muted' }, '(none)'));
        }
        panel.appendChild(srcBox);
      } else if (activeStepId === 'order') {
        const ord = sc.paper_order;
        const g = el(d, 'div', { className: 'detail-grid' });
        g.appendChild(this._kv('Order Status', ord.status));
        g.appendChild(this._kv('Mode', ord.mode));
        g.appendChild(this._kv('Symbol / Side / Type', `${ord.symbol || 'N/A'} / ${ord.side || 'NONE'} / ${ord.order_type || 'NONE'}`));
        g.appendChild(this._kv('Qty / Filled Qty', `${ord.quantity} / ${ord.filled_qty}`));
        g.appendChild(this._kv('Market / Limit Px', `${formatUsd(ord.market_price)} / ${formatUsd(ord.limit_price)}`));
        g.appendChild(this._kv('Avg Fill / Slippage', `${formatUsd(ord.avg_fill_price)} / ${ord.slippage_points ?? 'N/A'}`));
        g.appendChild(this._kv('Simulated Fee', formatUsd(ord.fee_usd)));
        g.appendChild(this._kv('Client Order ID', ord.client_order_id || 'null'));
        panel.appendChild(g);

        if (ord.rejection_reason) {
          const cls = ord.status === 'REJECTED' || ord.status === 'UNVERIFIABLE_LEGACY_FEE' ? 'callout callout-bad' : 'callout';
          panel.appendChild(el(d, 'div', { className: cls }, ord.rejection_reason));
        }

        const tranches = ord.execution_records;
        if (Array.isArray(tranches) && tranches.length > 0) {
          const wrap = el(d, 'div', { className: 'table-wrap' });
          const table = el(d, 'table');
          const thead = el(d, 'thead');
          const hr = el(d, 'tr');
          ['Seq', 'Qty', 'Price ($)', 'Fee ($)', 'Executed At (UTC)'].forEach((h) => hr.appendChild(el(d, 'th', null, h)));
          thead.appendChild(hr);
          table.appendChild(thead);

          const tbody = el(d, 'tbody');
          tranches.forEach((tr) => {
            const row = el(d, 'tr');
            row.appendChild(el(d, 'td', { className: 'mono' }, tr.seq));
            row.appendChild(el(d, 'td', { className: 'mono' }, tr.qty));
            row.appendChild(el(d, 'td', { className: 'mono' }, Number(tr.price).toFixed(4)));
            row.appendChild(el(d, 'td', { className: 'mono' }, Number(tr.fee).toFixed(2)));
            row.appendChild(el(d, 'td', { className: 'mono' }, tr.executed_at));
            tbody.appendChild(row);
          });
          table.appendChild(tbody);
          wrap.appendChild(table);
          panel.appendChild(wrap);
        } else {
          panel.appendChild(
            el(
              d,
              'div',
              { className: 'callout' },
              tranches === null
                ? 'execution_records: null (no durable server fill records exist on this legacy order).'
                : 'execution_records: [] (zero executions recorded).'
            )
          );
        }
      } else if (activeStepId === 'audit') {
        const aud = sc.subledger_audit;
        const ord = sc.paper_order;
        const g = el(d, 'div', { className: 'detail-grid' });
        g.appendChild(this._kv('Reconcile Balanced', String(aud.reconcile_balanced)));
        g.appendChild(this._kv('Provenance Source', aud.provenance_source));
        g.appendChild(this._kv('Cash Before -> After', `${formatUsd(aud.cash_before_usd)} -> ${formatUsd(aud.cash_after_usd)}`));
        g.appendChild(this._kv('Cash Delta', formatUsd(aud.cash_delta_usd)));
        g.appendChild(this._kv('Market Value', formatUsd(aud.market_value_usd)));
        g.appendChild(this._kv('NAV Before -> After', `${formatUsd(aud.nav_before_usd)} -> ${formatUsd(aud.nav_after_usd)}`));
        g.appendChild(this._kv('Unrealized P&L', formatUsd(aud.unrealized_pnl_usd)));
        g.appendChild(this._kv('Client Snapshot Ignored', String(aud.client_snapshot_ignored)));
        panel.appendChild(g);

        panel.appendChild(
          el(
            d,
            'div',
            { className: aud.reconcile_balanced ? 'callout callout-good' : 'callout callout-bad' },
            aud.provenance_reason
          )
        );
        panel.appendChild(
          el(
            d,
            'div',
            { className: 'callout callout-warn' },
            `Provenance Truth: Durable execution proof comes strictly from execution_records. Transient cumulative_fee=${String(ord.transient_cumulative_fee_attr)} is an in-memory Python attribute only (cumulative_fee_db_column=${String(ord.cumulative_fee_db_column)} — NOT a persisted database column).`
          )
        );

        if (Array.isArray(aud.positions) && aud.positions.length > 0) {
          const wrap = el(d, 'div', { className: 'table-wrap' });
          const table = el(d, 'table');
          const thead = el(d, 'thead');
          const hr = el(d, 'tr');
          ['Symbol', 'Qty', 'Avg Cost ($)', 'Last Price ($)', 'Market Value ($)'].forEach((h) => hr.appendChild(el(d, 'th', null, h)));
          thead.appendChild(hr);
          table.appendChild(thead);
          const tbody = el(d, 'tbody');
          aud.positions.forEach((p) => {
            const row = el(d, 'tr');
            row.appendChild(el(d, 'td', { className: 'mono' }, p.symbol));
            row.appendChild(el(d, 'td', { className: 'mono' }, p.quantity));
            row.appendChild(el(d, 'td', { className: 'mono' }, Number(p.avg_cost).toFixed(4)));
            row.appendChild(el(d, 'td', { className: 'mono' }, Number(p.last_price).toFixed(4)));
            row.appendChild(el(d, 'td', { className: 'mono' }, Number(p.market_value).toFixed(2)));
            tbody.appendChild(row);
          });
          table.appendChild(tbody);
          wrap.appendChild(table);
          panel.appendChild(wrap);
        }
      } else if (activeStepId === 'briefing') {
        const br = sc.daily_briefing;
        panel.appendChild(el(d, 'h3', null, br.headline));
        const k = br.kpis;
        const g = el(d, 'div', { className: 'detail-grid' });
        g.appendChild(this._kv('Status Tag', br.status_tag));
        g.appendChild(this._kv('Expected / Observed / Missed', `${k.expected_runs} / ${k.observed_runs} / ${k.missed_runs}`));
        g.appendChild(this._kv('Filled / Rejected Orders', `${k.filled_orders} / ${k.rejected_orders}`));
        g.appendChild(this._kv('NAV (USD)', formatUsd(k.nav_usd)));
        g.appendChild(this._kv('Cash (USD)', formatUsd(k.cash_usd)));
        panel.appendChild(g);

        if (Array.isArray(br.alerts) && br.alerts.length > 0) {
          br.alerts.forEach((a) => {
            panel.appendChild(el(d, 'div', { className: 'callout callout-bad' }, a));
          });
        }
        panel.appendChild(el(d, 'p', { className: 'mono muted' }, 'DB Evidence Links: ' + br.evidence_links.join(' | ')));
        panel.appendChild(el(d, 'div', { className: 'callout callout-warn' }, 'Unsupported Scope Note: ' + br.unsupported_capabilities_note));
      }

      card.appendChild(panel);
      return card;
    }

    _renderFeedbackMock() {
      const d = this.doc;
      const card = el(d, 'section', { className: 'card', 'data-section': 'feedback' });
      const top = el(d, 'div', { className: 'brand-chip-row' });
      top.appendChild(el(d, 'span', { className: 'badge badge-warn' }, 'INERT LOCAL MOCK ONLY'));
      top.appendChild(el(d, 'span', { className: 'badge' }, 'Category B Pre-Publish Gate Pending'));
      card.appendChild(top);

      card.appendChild(el(d, 'h2', null, 'Evaluator Feedback Preview (Local Mock — Zero Network Submission)'));
      card.appendChild(
        el(
          d,
          'p',
          { className: 'muted' },
          'Privacy Notice: This Phase 4 build includes zero telemetry, zero cookies, zero external form backend, and zero analytics. Clicking Preview formats a local JSON record in-memory only.'
        )
      );

      const grid = el(d, 'div', { className: 'feedback-grid' });

      const gPersona = el(d, 'div', { className: 'field-group' });
      gPersona.appendChild(el(d, 'label', { for: 'fb-persona' }, 'Evaluator Background / Persona'));
      const selPersona = el(d, 'select', { id: 'fb-persona', 'data-field': 'persona' });
      [
        ['quant_practitioner', 'Active discretionary/systematic trader'],
        ['engineer_reviewer', 'Software / security engineer'],
        ['product_collaborator', 'Prospective collaborator / beta evaluator'],
      ].forEach(([val, lbl]) => {
        const opt = el(d, 'option', { value: val }, lbl);
        if (this.state.feedbackDraft.persona === val) opt.setAttribute('selected', 'selected');
        selPersona.appendChild(opt);
      });
      selPersona.addEventListener('change', (ev) => {
        this.state.feedbackDraft.persona = ev.target.value;
      });
      gPersona.appendChild(selPersona);
      grid.appendChild(gPersona);

      const gLikelihood = el(d, 'div', { className: 'field-group' });
      gLikelihood.appendChild(el(d, 'label', { for: 'fb-likelihood' }, 'Return Likelihood (1-5)'));
      const selLikelihood = el(d, 'select', { id: 'fb-likelihood', 'data-field': 'likelihood' });
      ['1', '2', '3', '4', '5'].forEach((n) => {
        const opt = el(d, 'option', { value: n }, `${n} / 5`);
        if (this.state.feedbackDraft.return_likelihood === n) opt.setAttribute('selected', 'selected');
        selLikelihood.appendChild(opt);
      });
      selLikelihood.addEventListener('change', (ev) => {
        this.state.feedbackDraft.return_likelihood = ev.target.value;
      });
      gLikelihood.appendChild(selLikelihood);
      grid.appendChild(gLikelihood);

      const gUseCase = el(d, 'div', { className: 'field-group' });
      gUseCase.appendChild(el(d, 'label', { for: 'fb-usecase' }, 'Intended Use Case'));
      const inUseCase = el(d, 'input', {
        id: 'fb-usecase',
        type: 'text',
        value: this.state.feedbackDraft.use_case,
        placeholder: 'e.g. Inspecting journaled trade discipline',
        'data-field': 'use_case',
      });
      inUseCase.addEventListener('input', (ev) => {
        this.state.feedbackDraft.use_case = ev.target.value;
      });
      gUseCase.appendChild(inUseCase);
      grid.appendChild(gUseCase);

      const gConfusion = el(d, 'div', { className: 'field-group' });
      gConfusion.appendChild(el(d, 'label', { for: 'fb-confusion' }, 'Points of Confusion'));
      const inConfusion = el(d, 'input', {
        id: 'fb-confusion',
        type: 'text',
        value: this.state.feedbackDraft.confusion,
        placeholder: 'e.g. Any unclear field or audit step',
        'data-field': 'confusion',
      });
      inConfusion.addEventListener('input', (ev) => {
        this.state.feedbackDraft.confusion = ev.target.value;
      });
      gConfusion.appendChild(inConfusion);
      grid.appendChild(gConfusion);

      const gCaps = el(d, 'div', { className: 'field-group' });
      gCaps.appendChild(el(d, 'label', { for: 'fb-caps' }, 'Requested Beta Capabilities'));
      const inCaps = el(d, 'input', {
        id: 'fb-caps',
        type: 'text',
        value: this.state.feedbackDraft.requested_capabilities,
        placeholder: 'e.g. Paper replay export',
        'data-field': 'requested_capabilities',
      });
      inCaps.addEventListener('input', (ev) => {
        this.state.feedbackDraft.requested_capabilities = ev.target.value;
      });
      gCaps.appendChild(inCaps);
      grid.appendChild(gCaps);

      card.appendChild(grid);

      const actions = el(d, 'div', { className: 'stepper-controls' });
      const previewBtn = el(d, 'button', {
        type: 'button',
        className: 'btn btn-primary',
        'data-action': 'preview-feedback',
      }, 'Preview Local Feedback Record (No Network)');
      previewBtn.addEventListener('click', () => this.submitMockFeedback());
      actions.appendChild(previewBtn);

      const mailHref = sanitizeExternalUrl('mailto:feedback-placeholder@example.invalid?subject=MetaMuse%20Synthetic%20Showcase%20Feedback');
      if (mailHref) {
        actions.appendChild(
          el(
            d,
            'a',
            { href: mailHref, 'data-role': 'mailto-placeholder' },
            'Pre-Publish Placeholder Mailto Link (Pending Owner Category B Approval)'
          )
        );
      }
      card.appendChild(actions);

      if (this.state.feedbackPreviewJson) {
        card.appendChild(el(d, 'pre', { className: 'code-block', 'data-role': 'feedback-preview' }, this.state.feedbackPreviewJson));
      }

      return card;
    }

    render(options = {}) {
      const focusDesc = this._captureFocusDescriptor(options && options.focusTarget ? options.focusTarget : null);
      const d = this.doc;
      this._clearContainer();

      const shell = el(d, 'div', { className: 'showcase-shell' });
      shell.appendChild(this._renderHero());
      shell.appendChild(this._renderStepper());
      shell.appendChild(this._renderScenarioSelector());
      shell.appendChild(this._renderWorkflowExplorer());
      shell.appendChild(this._renderFeedbackMock());
      this.container.appendChild(shell);

      this._restoreFocusDescriptor(focusDesc);
    }
  }

  function mountShowcaseApp() {
    if (typeof document === 'undefined') return null;
    const rootEl = document.getElementById('showcase-root');
    if (!rootEl) return null;
    return new ShowcaseApp(rootEl);
  }

  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', mountShowcaseApp);
    } else {
      mountShowcaseApp();
    }
  }

  const exported = {
    ShowcaseApp,
    WORKFLOW_STEPS,
    sanitizeExternalUrl,
    formatUsd,
    mountShowcaseApp,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = exported;
  }
  if (typeof window !== 'undefined') {
    window.ShowcaseApp = ShowcaseApp;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
