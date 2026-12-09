(function (global) {
  'use strict';

  const t = (source, ...values) => global.KabujiUI?.t(source, ...values) ?? (values.length
    ? source.replace(/\{(\d+)\}/g, (match, index) => index < values.length ? String(values[index]) : match)
    : source);

  const MAX_URL_LEN = 2048;
  const BKK_TZ = 'Asia/Bangkok';
  const NO_NEW_UPDATES = 'checked_no_new_updates';
  const NO_NEW_UPDATES_LABEL = 'ตรวจแล้ว ยังไม่มีอัปเดตใหม่';
  const COVERAGE_STATUS_LABELS = {
    news_found: 'พบข่าวสำคัญ',
    checked_no_major_news: 'ตรวจแล้ว (ไม่มีข่าวสำคัญ)',
    [NO_NEW_UPDATES]: NO_NEW_UPDATES_LABEL,
    failed: 'ตรวจไม่สำเร็จ',
    not_checked: 'ยังไม่ได้ตรวจ',
  };
  const CLAIM_STATUS_LABELS = {
    reported: 'มีรายงานข่าว',
    unconfirmed: 'ยังไม่ยืนยัน (รอตรวจสอบ)',
    conflicting: 'ข้อมูลขัดแย้ง',
  };
  const CATEGORY_LABELS = {
    earnings: 'ผลประกอบการ',
    guidance: 'คาดการณ์/แนวโน้ม',
    regulatory: 'กฎระเบียบ/ภาครัฐ',
    management: 'ผู้บริหาร/องค์กร',
    litigation: 'คดีความ/ข้อพิพาท',
    ma: 'ควบรวม/ซื้อกิจการ',
    macro: 'เศรษฐกิจมหภาค',
    product: 'สินค้า/บริการ',
    dividend: 'ปันผล/ทุน',
    analyst: 'มุมมองนักวิเคราะห์',
    filing: 'เอกสารเปิดเผยบริษัท',
    other: 'อื่น ๆ',
  };

  function isEdgarDigest(digest) {
    const producer = digest && digest.producer;
    return producer && producer.kind === 'gemini_v2' && producer.provider === 'Google Gemini + SEC EDGAR';
  }

  function hasControlChars(str) {
    for (let i = 0; i < str.length; i++) {
      const code = str.charCodeAt(i);
      if (code < 32 || code === 127) return true;
    }
    return false;
  }

  function isForbiddenHostname(hostname) {
    if (!hostname) return true;
    const host = String(hostname).toLowerCase().replace(/^\[|\]$/g, '');
    if (
      host === 'localhost' ||
      host === 'localhost.localdomain' ||
      host === 'ip6-localhost' ||
      host === 'ip6-loopback' ||
      host === 'broadcasthost' ||
      host === 'metadata' ||
      host === 'metadata.google.internal' ||
      host.endsWith('.localhost') ||
      host.endsWith('.local') ||
      host.endsWith('.internal') ||
      host.endsWith('.arpa') ||
      host.endsWith('.localdomain') ||
      host.endsWith('.lan') ||
      host.endsWith('.home') ||
      host.endsWith('.corp') ||
      host.endsWith('.intranet')
    ) {
      return true;
    }
    if (/^\d{1,3}(\.\d{1,3}){3}$/.test(host)) return true;
    if (/^\d+$/.test(host)) return true;
    if (host.includes(':')) return true;
    if (!host.includes('.')) return true;
    return false;
  }

  function isSafeHttpsUrl(value) {
    if (typeof value !== 'string') return false;
    const trimmed = value.trim();
    if (!trimmed || trimmed.length > MAX_URL_LEN || hasControlChars(trimmed)) return false;
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol !== 'https:') return false;
      if (parsed.username !== '' || parsed.password !== '') return false;
      if (parsed.port !== '' && parsed.port !== '443') return false;
      if (isForbiddenHostname(parsed.hostname)) return false;
      return true;
    } catch (_) {
      return false;
    }
  }

  function getTodayBkkDateStr(nowMs) {
    const dt = nowMs !== undefined ? new Date(nowMs) : new Date();
    try {
      const fmt = new Intl.DateTimeFormat('en-CA', {
        timeZone: BKK_TZ,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      });
      const out = fmt.format(dt);
      if (/^\d{4}-\d{2}-\d{2}$/.test(out)) return out;
    } catch (_) {
      // Fallback UTC+7 computation
    }
    const bkk = new Date(dt.getTime() + 7 * 3600 * 1000);
    return bkk.toISOString().slice(0, 10);
  }

  function shiftDateStr(dateStr, deltaDays) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(dateStr || ''))) {
      return getTodayBkkDateStr();
    }
    const parts = dateStr.split('-').map(Number);
    const utcMs = Date.UTC(parts[0], parts[1] - 1, parts[2]) + deltaDays * 86400 * 1000;
    return new Date(utcMs).toISOString().slice(0, 10);
  }

  function formatBkkDateTime(isoStr) {
    if (!isoStr) return t("ไม่มีข้อมูล");
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return t("รูปแบบเวลาไม่ถูกต้อง");
    try {
      const formatted = d.toLocaleString(global.KabujiUI?.locale() || 'th-TH', {
        timeZone: BKK_TZ,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      });
      return formatted + " " + t("(เวลาไทย BKK)");
    } catch (_) {
      const bkk = new Date(d.getTime() + 7 * 3600 * 1000);
      return bkk.toISOString().replace('T', ' ').slice(0, 19) + " " + t("(เวลาไทย BKK)");
    }
  }

  function maskSecretValue(secret) {
    if (!secret || typeof secret !== 'string') return '';
    if (secret.length <= 12) return '••••••••••••';
    return secret.slice(0, 6) + '••••••••••••••••••••••••' + secret.slice(-4);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    if (!node) return;
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function setTestId(node, id) {
    if (node && typeof node.setAttribute === 'function') {
      node.setAttribute('data-testid', id);
    }
    return node;
  }

  function buildMetaBox(labelText, valueText, testId) {
    const box = el('div', 'pn-meta-box');
    const lbl = el('span', 'pn-meta-label', labelText);
    const val = el('span', 'pn-meta-value', valueText);
    if (testId) setTestId(val, testId);
    box.appendChild(lbl);
    box.appendChild(val);
    return box;
  }

  function buildBanner(kind, title, desc, actionBtn) {
    const cls =
      kind === 'success'
        ? 'pn-banner pn-banner-success'
        : kind === 'warn'
          ? 'pn-banner pn-banner-warn'
          : kind === 'danger'
            ? 'pn-banner pn-banner-danger'
            : 'pn-banner pn-banner-info';
    const box = el('div', cls);
    box.setAttribute('role', 'status');
    const body = el('div', 'pn-banner-body');
    body.appendChild(el('p', 'pn-banner-title', title));
    if (desc) body.appendChild(el('p', 'pn-banner-desc', desc));
    box.appendChild(body);
    if (actionBtn) box.appendChild(actionBtn);
    return box;
  }

  class PortfolioNewsPanel {
    constructor(containerElement, options) {
      options = options || {};
      if (typeof containerElement === 'string') {
        if (containerElement.charAt(0) === '#') containerElement = containerElement.substring(1);
        containerElement = document.getElementById(containerElement);
      }
      if (!containerElement || !containerElement.appendChild) {
        throw new Error('PortfolioNewsPanel requires a valid container element');
      }
      const provider = options.provider;
      if (!provider || typeof provider.getDigest !== 'function') {
        throw new Error('PortfolioNewsPanel requires provider.getDigest');
      }

      this.container = containerElement;
      this.provider = provider;
      this.dataSource = ['api', 'synthetic'].includes(options.dataSource) ? options.dataSource : 'unknown';
      this.principalRole = ['PUBLIC', 'HUMAN', 'MUSE'].includes(options.principalRole) ? options.principalRole : 'PUBLIC';
      this.hasActionSession = Boolean(options.hasActionSession);
      this.onRequireLogin = typeof options.onRequireLogin === 'function' ? options.onRequireLogin : null;
      this.onRequireActionSession = typeof options.onRequireActionSession === 'function' ? options.onRequireActionSession : null;
      this.apiBaseForDocs = options.apiBaseForDocs || '<API_BASE>';

      this.selectedDate = /^\d{4}-\d{2}-\d{2}$/.test(String(options.initialDate || ''))
        ? options.initialDate
        : getTodayBkkDateStr();
      this.selectedRevision = null;
      this.selectedSymbolFilter = 'ALL';

      this.digestData = null;
      this.holdingsData = null;
      this.tokensList = [];
      this.loading = false;
      this.loadingTokens = false;
      this.errorState = null;

      // Transient owner capability-token issuance UI state (never persisted to browser storage)
      this.issuedSecret = null;
      this.issuedSecretVisible = false;
      this.tokenActionBusy = false;
      this.tokenStatusMsg = null; // { kind: 'info'|'warn'|'danger'|'success', text: string }
      this.tokenDraftLabel = '';
      this.tokenDraftTtl = '7';
      this.tokenDraftScopes = new Set(['holdings:read', 'news:read', 'news:write']);

      this.sessionEpoch = 0;
      this.loadToken = 0;
      this.tokenLoadSerial = 0;
      this.activeAbortController = null;
      this.tokenAbortController = null;
      this.destroyed = false;

      this.buildDom();
      this.render();
    }

    buildDom() {
      const root = el('div', 'pn-panel');
      setTestId(root, 'portfolio-news-panel');
      this.root = root;
      clearNode(this.container);
      this.container.appendChild(root);
    }

    _abortPendingReads() {
      if (this.activeAbortController && typeof this.activeAbortController.abort === 'function') {
        try {
          this.activeAbortController.abort();
        } catch (_) {}
      }
      this.activeAbortController = null;
    }

    _abortPendingTokens() {
      if (this.tokenAbortController && typeof this.tokenAbortController.abort === 'function') {
        try {
          this.tokenAbortController.abort();
        } catch (_) {}
      }
      this.tokenAbortController = null;
    }

    setAuthContext(ctx) {
      if (this.destroyed) return;
      ctx = ctx || {};
      const nextRole = ['PUBLIC', 'HUMAN', 'MUSE'].includes(ctx.principalRole) ? ctx.principalRole : 'PUBLIC';
      const nextAction = Boolean(ctx.hasActionSession);
      const roleChanged = nextRole !== this.principalRole;

      this.hasActionSession = nextAction;
      if (ctx.apiBaseForDocs) this.apiBaseForDocs = String(ctx.apiBaseForDocs);

      if (roleChanged) {
        this.principalRole = nextRole;
        this.sessionEpoch++;
        this.loadToken++;
        this.tokenLoadSerial++;
        this._abortPendingReads();
        this._abortPendingTokens();
        this.digestData = null;
        this.holdingsData = null;
        this.tokensList = [];
        this.issuedSecret = null;
        this.issuedSecretVisible = false;
        this.tokenStatusMsg = null;
        this.errorState = null;
        this.loading = false;
        this.loadingTokens = false;
        this.selectedSymbolFilter = 'ALL';
      }
      this.render();
    }

    clearSessionData() {
      if (this.destroyed) return;
      this.sessionEpoch++;
      this.loadToken++;
      this.tokenLoadSerial++;
      this._abortPendingReads();
      this._abortPendingTokens();
      this.principalRole = 'PUBLIC';
      this.hasActionSession = false;
      this.digestData = null;
      this.holdingsData = null;
      this.tokensList = [];
      this.issuedSecret = null;
      this.issuedSecretVisible = false;
      this.tokenStatusMsg = null;
      this.errorState = null;
      this.loading = false;
      this.loadingTokens = false;
      this.selectedSymbolFilter = 'ALL';
      this.render();
    }

    setDate(dateStr, options) {
      if (this.destroyed) return Promise.resolve(false);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(String(dateStr || ''))) return Promise.resolve(false);
      this.selectedDate = dateStr;
      this.selectedRevision = Number.isInteger(options?.revision) && options.revision > 0 ? options.revision : null;
      this.selectedSymbolFilter = 'ALL';
      if (options && options.skipLoad) {
        this.render();
        return Promise.resolve(true);
      }
      return this.refresh();
    }

    setSymbolFilter(sym) {
      if (this.destroyed) return;
      this.selectedSymbolFilter = sym || 'ALL';
      this.render();
    }

    async refresh() {
      if (this.destroyed) return false;
      if (this.principalRole !== 'HUMAN') {
        this.render();
        return false;
      }

      const myLoadToken = ++this.loadToken;
      const myEpoch = this.sessionEpoch;
      const targetDate = this.selectedDate;
      const targetRevision = this.selectedRevision;

      this._abortPendingReads();
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      this.activeAbortController = controller;
      const signal = controller ? controller.signal : undefined;

      this.loading = true;
      this.errorState = null;
      this.render();

      try {
        const digestPromise = Promise.resolve(
          this.provider.getDigest({ date: targetDate, signal, ...(targetRevision ? { revision: targetRevision } : {}) })
        );
        const holdingsPromise =
          typeof this.provider.getHoldings === 'function'
            ? Promise.resolve(this.provider.getHoldings({ signal })).catch(() => null)
            : Promise.resolve(null);

        const [digestRes, holdingsRes] = await Promise.all([digestPromise, holdingsPromise]);
        if (
          this.destroyed ||
          myLoadToken !== this.loadToken ||
          myEpoch !== this.sessionEpoch ||
          this.selectedDate !== targetDate ||
          this.selectedRevision !== targetRevision ||
          this.principalRole !== 'HUMAN'
        ) {
          return false;
        }
        if (!digestRes || typeof digestRes !== 'object') {
          throw new Error(t("ข้อมูลตอบกลับของรายงานข่าวไม่สมบูรณ์"));
        }
        this.digestData = digestRes;
        this.holdingsData = holdingsRes && typeof holdingsRes === 'object' ? holdingsRes : digestRes.holdings_status || null;
        this.loading = false;
        this.errorState = null;
        this.render();

        if (typeof this.provider.listTokens === 'function') {
          this.refreshTokens();
        }
        return true;
      } catch (err) {
        if (
          this.destroyed ||
          myLoadToken !== this.loadToken ||
          myEpoch !== this.sessionEpoch ||
          this.principalRole !== 'HUMAN'
        ) {
          return false;
        }
        if (err && err.name === 'AbortError') return false;
        const code = err && typeof err.httpStatus === 'number' ? err.httpStatus : null;
        let kind = 'error';
        let message = (err && err.message) || t("โหลดข้อมูลข่าวไม่สำเร็จ กรุณาลองใหม่");
        if (code === 503) {
          kind = 'service_unavailable';
          message =
            t("ระบบข่าวหุ้นในพอร์ตยังไม่พร้อมใช้งาน (schema portfolio_news ยังไม่ถูก init หรือฐานข้อมูลไม่พร้อม) — ไม่ fallback ไปยังข้อมูลตัวอย่าง");
        } else if (code === 401 || code === 403) {
          kind = 'auth_denied';
          message = t("ไม่มีสิทธิ์เข้าถึงข่าวหุ้นในพอร์ต กรุณาเข้าสู่ระบบด้วยสิทธิ์เจ้าของพอร์ต (Owner HUMAN)");
        }
        this.digestData = null;
        this.holdingsData = null;
        this.loading = false;
        this.errorState = { kind, code, message };
        this.render();
        return false;
      } finally {
        if (this.activeAbortController === controller) {
          this.activeAbortController = null;
        }
      }
    }

    async refreshTokens() {
      if (this.destroyed || this.principalRole !== 'HUMAN' || typeof this.provider.listTokens !== 'function') {
        return false;
      }
      const serial = ++this.tokenLoadSerial;
      const myEpoch = this.sessionEpoch;
      this._abortPendingTokens();
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      this.tokenAbortController = controller;
      this.loadingTokens = true;
      try {
        const res = await this.provider.listTokens({ signal: controller ? controller.signal : undefined });
        if (this.destroyed || serial !== this.tokenLoadSerial || myEpoch !== this.sessionEpoch || this.principalRole !== 'HUMAN') {
          return false;
        }
        this.tokensList = Array.isArray(res && res.tokens) ? res.tokens : [];
        this.loadingTokens = false;
        this.render();
        return true;
      } catch (err) {
        if (this.destroyed || serial !== this.tokenLoadSerial || myEpoch !== this.sessionEpoch) return false;
        if (err && err.name === 'AbortError') return false;
        this.loadingTokens = false;
        return false;
      } finally {
        if (this.tokenAbortController === controller) {
          this.tokenAbortController = null;
        }
      }
    }

    async handleIssueToken() {
      if (this.destroyed || this.principalRole !== 'HUMAN' || this.tokenActionBusy) return;
      if (typeof this.provider.issueToken !== 'function') return;
      if (this.onRequireActionSession && !this.onRequireActionSession()) {
        return;
      }
      const label = (this.tokenDraftLabel || '').trim();
      const ttl = Number(this.tokenDraftTtl);
      const scopes = Array.from(this.tokenDraftScopes);
      if (!label) {
        this.tokenStatusMsg = { kind: 'warn', text: t("กรุณาระบุชื่อเรียก (label) สำหรับ token ก่อนสร้าง") };
        this.render();
        return;
      }
      if (scopes.length === 0) {
        this.tokenStatusMsg = { kind: 'warn', text: t("กรุณาเลือกสิทธิ์ (scope) อย่างน้อย 1 รายการ") };
        this.render();
        return;
      }
      if (!Number.isInteger(ttl) || ttl < 1 || ttl > 30) {
        this.tokenStatusMsg = { kind: 'warn', text: t("อายุ token (ttl_days) ต้องเป็นจำนวนเต็มระหว่าง 1 ถึง 30 วัน") };
        this.render();
        return;
      }

      const myEpoch = this.sessionEpoch;
      this.tokenActionBusy = true;
      this.tokenStatusMsg = null;
      this.render();
      try {
        const issued = await this.provider.issueToken({ label, scopes, ttl_days: ttl });
        if (this.destroyed || myEpoch !== this.sessionEpoch || this.principalRole !== 'HUMAN') return;
        this.issuedSecret = issued && issued.token ? String(issued.token) : null;
        this.issuedSecretVisible = false;
        this.tokenDraftLabel = '';
        this.tokenStatusMsg = {
          kind: 'success',
          text: t("ออก Scoped Token เรียบร้อยแล้ว — คัดลอกเก็บไว้ตอนนี้ เพราะระบบจะไม่แสดงรหัสเต็มซ้ำอีก"),
        };
        await this.refreshTokens();
      } catch (err) {
        if (this.destroyed || myEpoch !== this.sessionEpoch) return;
        this.tokenStatusMsg = {
          kind: 'danger',
          text: (err && err.message) || t("สร้าง Token ไม่สำเร็จ"),
        };
      } finally {
        if (!this.destroyed) {
          this.tokenActionBusy = false;
          this.render();
        }
      }
    }

    async handleRevokeToken(tokenId) {
      if (this.destroyed || this.principalRole !== 'HUMAN' || this.tokenActionBusy) return;
      if (typeof this.provider.revokeToken !== 'function') return;
      if (this.onRequireActionSession && !this.onRequireActionSession()) {
        return;
      }
      const myEpoch = this.sessionEpoch;
      this.tokenActionBusy = true;
      this.tokenStatusMsg = null;
      this.render();
      try {
        await this.provider.revokeToken(tokenId);
        if (this.destroyed || myEpoch !== this.sessionEpoch || this.principalRole !== 'HUMAN') return;
        this.tokenStatusMsg = { kind: 'info', text: t("เพิกถอน Token (") + tokenId + t(") เรียบร้อยแล้ว") };
        await this.refreshTokens();
      } catch (err) {
        if (this.destroyed || myEpoch !== this.sessionEpoch) return;
        this.tokenStatusMsg = { kind: 'danger', text: (err && err.message) || t("เพิกถอน Token ไม่สำเร็จ") };
      } finally {
        if (!this.destroyed) {
          this.tokenActionBusy = false;
          this.render();
        }
      }
    }

    clearIssuedSecret() {
      this.issuedSecret = null;
      this.issuedSecretVisible = false;
      this.render();
    }

    _collectSymbols() {
      const syms = new Set();
      const cov = (this.digestData && this.digestData.coverage) || [];
      for (const c of cov) {
        if (c && c.symbol) syms.add(c.symbol);
      }
      const items = (this.digestData && this.digestData.items) || [];
      for (const it of items) {
        if (it && Array.isArray(it.symbols)) {
          for (const s of it.symbols) syms.add(s);
        }
      }
      const holdings = (this.holdingsData && this.holdingsData.positions) || (this.digestData && this.digestData.holdings_status && this.digestData.holdings_status.positions) || [];
      for (const p of holdings) {
        if (p && p.symbol) syms.add(p.symbol);
      }
      return Array.from(syms).sort();
    }

    _renderHeader(root) {
      const header = el('div', 'pn-header');
      const titleGroup = el('div', 'pn-title-group');
      titleGroup.appendChild(el('h2', 'pn-title', t("ข่าวหุ้นในพอร์ต (Portfolio News V1)")));

      const srcBadge = el(
        'span',
        this.dataSource === 'synthetic' ? 'pn-badge pn-badge-synthetic' : 'pn-badge',
        this.dataSource === 'synthetic'
          ? t('SYNTHETIC PREVIEW')
          : this.dataSource === 'api'
            ? t("API ของระบบ")
            : t("แหล่งข้อมูลไม่ระบุ / UNKNOWN")
      );
      setTestId(srcBadge, 'pn-source-mode-badge');
      titleGroup.appendChild(srcBadge);

      const hStatus = this.holdingsData || (this.digestData && this.digestData.holdings_status) || null;
      if (hStatus) {
        const fresh = hStatus.freshness;
        const freshText =
          fresh === 'fresh'
            ? t("ข้อมูลพอร์ตล่าสุด (Fresh)")
            : fresh === 'stale'
              ? t("ข้อมูลพอร์ตเก่า (Stale)")
              : fresh === 'future'
                ? t("เวลาพอร์ตผิดปกติ (Future)")
                : fresh === 'corrupt'
                  ? t("ข้อมูลพอร์ตเสียหาย (Corrupt)")
                  : t("ไม่พบข้อมูลพอร์ต");
        const freshCls =
          fresh === 'fresh'
            ? 'pn-badge pn-badge-fresh'
            : fresh === 'stale'
              ? 'pn-badge pn-badge-stale'
              : 'pn-badge pn-badge-danger';
        const fb = el('span', freshCls, freshText);
        setTestId(fb, 'pn-freshness-badge');
        titleGroup.appendChild(fb);
      }

      header.appendChild(titleGroup);
      root.appendChild(header);

      const sourceBar = el('div', 'pn-source-bar');
      const sourceLine = el('div', 'pn-source-line');
      const srcPill = el('span', 'pn-badge', t("แหล่งพอร์ต: พอร์ตส่วนตัวที่ sync เก็บไว้ (personal_primary · broker_cached_personal)"));
      setTestId(srcPill, 'pn-portfolio-source-label');
      sourceLine.appendChild(srcPill);
      sourceBar.appendChild(sourceLine);
      sourceBar.appendChild(
        el(
          'p',
          'pn-source-note',
          t('ข่าวอ้างอิงหุ้นในพอร์ตส่วนตัว (ไม่ใช้ข้อมูลจาก paper main/playground) หน้าเว็บอ่านรายงานที่บันทึกไว้')
        )
      );

      if (this.principalRole === 'HUMAN' && (this.digestData || this.holdingsData)) {
        const metaGrid = el('div', 'pn-meta-grid');
        const repDate = (this.digestData && this.digestData.report_date) || this.selectedDate;
        const winStart = this.digestData && this.digestData.window_start_utc;
        const winEnd = this.digestData && this.digestData.window_end_utc;
        const winText =
          winStart && winEnd
            ? repDate + ' (BKK) · UTC ' + winStart.slice(11, 16) + '–' + winEnd.slice(11, 16)
            : repDate + ' (Asia/Bangkok)';
        metaGrid.appendChild(buildMetaBox(t("วันรายงานข่าว"), winText, 'pn-meta-report-date'));

        const asOf = hStatus && hStatus.holdings_as_of ? formatBkkDateTime(hStatus.holdings_as_of) : t("ไม่มี snapshot");
        const ageTxt =
          hStatus && typeof hStatus.age_hours === 'number'
            ? " " + t("· อายุ") + " " + hStatus.age_hours.toFixed(1) + " " + t("ชม.")
            : '';
        const snapTxt = hStatus && hStatus.snapshot_id ? ' (snapshot #' + hStatus.snapshot_id + ')' : '';
        metaGrid.appendChild(buildMetaBox(t("เวลาข้อมูลพอร์ตส่วนตัว"), asOf + ageTxt + snapTxt, 'pn-meta-holdings-as-of'));

        const dig = this.digestData && this.digestData.digest;
        const recText = dig
          ? formatBkkDateTime(dig.received_at) + " " + t("· ฉบับที่") + " " + dig.revision + " " + t("· โดย") + " " + (dig.submitter_identity || '-')
          : t("ยังไม่มีรายงานสำหรับวันที่นี้");
        metaGrid.appendChild(buildMetaBox(t("รายงานข่าวล่าสุดที่รับเข้า"), recText, 'pn-meta-digest-received'));

        if (dig && dig.producer) {
          const pInfo = [dig.producer.kind, dig.producer.provider, dig.producer.model].filter(Boolean).join(' / ');
          metaGrid.appendChild(
            buildMetaBox(
              t("ข้อมูลผู้ส่ง (client-reported metadata)"),
              (pInfo || 'external_agent') + " " + t("— ข้อความ provider/model เป็นข้อมูลที่ผู้ส่งใส่มาเอง ยังไม่ยืนยันตัวตนอัตโนมัติ"),
              'pn-meta-producer'
            )
          );
        }
        if (isEdgarDigest(dig)) {
          sourceBar.appendChild(el('p', 'pn-source-note', t('รายงานชุดนี้ตรวจเอกสารสำคัญใน SEC EDGAR และสรุปข้อมูลประกอบเอกสารด้วย Gemini')));
        }
        sourceBar.appendChild(metaGrid);
      }

      root.appendChild(sourceBar);
    }

    _renderControls(root) {
      const controls = el('div', 'pn-controls');

      const dateGroup = el('div', 'pn-control-group');
      const prevBtn = el('button', 'pn-btn', t("วันก่อนหน้า"));
      prevBtn.type = 'button';
      setTestId(prevBtn, 'pn-prev-date-btn');
      prevBtn.addEventListener('click', () => this.setDate(shiftDateStr(this.selectedDate, -1)));

      const dateCol = el('div', 'pn-field-col');
      const dateLbl = el('label', 'pn-label', t("วันที่รายงาน (BKK)"));
      const dateInput = el('input', 'pn-input');
      dateInput.type = 'date';
      dateInput.id = 'pn-date-input-field';
      dateInput.value = this.selectedDate;
      dateLbl.setAttribute('for', dateInput.id);
      setTestId(dateInput, 'pn-date-input');
      dateInput.addEventListener('change', (ev) => {
        const val = ev && ev.target ? ev.target.value : '';
        if (/^\d{4}-\d{2}-\d{2}$/.test(val)) this.setDate(val);
      });
      dateCol.appendChild(dateLbl);
      dateCol.appendChild(dateInput);

      const nextBtn = el('button', 'pn-btn', t("วันถัดไป"));
      nextBtn.type = 'button';
      setTestId(nextBtn, 'pn-next-date-btn');
      nextBtn.addEventListener('click', () => this.setDate(shiftDateStr(this.selectedDate, 1)));

      const todayBtn = el('button', 'pn-btn', t("วันนี้"));
      todayBtn.type = 'button';
      setTestId(todayBtn, 'pn-today-btn');
      todayBtn.addEventListener('click', () => this.setDate(getTodayBkkDateStr()));

      dateGroup.appendChild(prevBtn);
      dateGroup.appendChild(dateCol);
      dateGroup.appendChild(nextBtn);
      dateGroup.appendChild(todayBtn);
      if (this.selectedRevision) {
        const latest = el('button', 'pn-btn', t('ดูรายงานล่าสุดของวัน'));
        latest.type = 'button';
        latest.addEventListener('click', () => this.setDate(this.selectedDate));
        dateGroup.appendChild(latest);
      }
      controls.appendChild(dateGroup);

      const filterCol = el('div', 'pn-field-col');
      const symLbl = el('label', 'pn-label', t("กรองตามหุ้น"));
      const symSel = el('select', 'pn-select');
      symSel.id = 'pn-symbol-filter-select';
      symLbl.setAttribute('for', symSel.id);
      setTestId(symSel, 'pn-symbol-filter');
      const symbols = this._collectSymbols();
      const optAll = el('option', '', t("ทุกหุ้นในพอร์ต (") + symbols.length + ')');
      optAll.value = 'ALL';
      symSel.appendChild(optAll);
      for (const s of symbols) {
        const opt = el('option', '', s);
        opt.value = s;
        symSel.appendChild(opt);
      }
      symSel.value = symbols.includes(this.selectedSymbolFilter) ? this.selectedSymbolFilter : 'ALL';
      symSel.addEventListener('change', (ev) => {
        const val = ev && ev.target ? ev.target.value : 'ALL';
        this.setSymbolFilter(val);
      });
      filterCol.appendChild(symLbl);
      filterCol.appendChild(symSel);
      controls.appendChild(filterCol);

      const refreshBtn = el('button', 'pn-btn pn-btn-primary', this.loading ? t("กำลังโหลด...") : t("โหลดข้อมูลข่าวล่าสุด"));
      refreshBtn.type = 'button';
      refreshBtn.setAttribute('aria-disabled', String(this.loading));
      setTestId(refreshBtn, 'pn-refresh-btn');
      refreshBtn.addEventListener('click', () => {
        if (!this.loading) this.refresh();
      });
      controls.appendChild(refreshBtn);

      const hint = el(
        'p',
        'pn-refresh-hint',
        t("การโหลดซ้ำเป็นการอ่านรายงานที่ agent ส่งไว้แล้วในฐานข้อมูลเท่านั้น — ไม่ได้เรียกค้นข่าวสดจากอินเทอร์เน็ต หรือ sync ข้อมูลกับโบรกเกอร์")
      );
      controls.appendChild(hint);

      root.appendChild(controls);
    }

    _renderStatusBanners(root) {
      if (this.loading) {
        root.appendChild(
          buildBanner(
            'info',
            t("กำลังโหลดข่าวหุ้นในพอร์ต..."),
            t("กำลังดึงรายงานข่าววันที่") + " " + this.selectedDate + " " + t("และสถานะพอร์ตส่วนตัวจากเซิร์ฟเวอร์")
          )
        );
        return;
      }

      if (this.errorState) {
        const retryBtn = el('button', 'pn-btn pn-btn-primary', t("ลองโหลดใหม่"));
        retryBtn.type = 'button';
        setTestId(retryBtn, 'pn-retry-btn');
        retryBtn.addEventListener('click', () => this.refresh());
        const b = buildBanner(
          'danger',
          this.errorState.kind === 'service_unavailable'
            ? t("บริการข่าวหุ้นในพอร์ตยังไม่พร้อมใช้งาน (503)")
            : this.errorState.kind === 'auth_denied'
              ? t("สิทธิ์การเข้าถึงไม่ถูกต้อง")
              : t("โหลดข้อมูลข่าวไม่สำเร็จ"),
          this.errorState.message,
          retryBtn
        );
        setTestId(b, 'pn-error-banner');
        root.appendChild(b);
        return;
      }

      if (!this.digestData) return;

      const hStatus = this.holdingsData || this.digestData.holdings_status || null;
      if (hStatus) {
        if (hStatus.state === 'holdings_unavailable') {
          const reasonMap = {
            no_snapshot: t("ยังไม่พบ snapshot พอร์ตส่วนตัวที่ sync ไว้ (ห้ามใช้พอร์ตจำลอง main/playground แทน)"),
            ambiguous_account: t("พบ snapshot มากกว่า 1 บัญชี — V1 ระงับการอ่านเพื่อป้องกันข้อมูลปะปน"),
            corrupt_snapshot: t("ข้อมูล snapshot พอร์ตส่วนตัวเสียหายหรือไม่สมบูรณ์"),
            future_timestamp: t("เวลาบันทึก snapshot อยู่ในอนาคต จึงไม่ถือว่าข้อมูลสดใหม่"),
          };
          const b = buildBanner(
            'danger',
            t("ไม่สามารถใช้อ้างอิงพอร์ตส่วนตัวปัจจุบันได้ (") + (hStatus.reason || 'unavailable') + ')',
            reasonMap[hStatus.reason] || t("กรุณาตรวจสอบการ sync พอร์ตส่วนตัวบนระบบ")
          );
          setTestId(b, 'pn-holdings-status-banner');
          root.appendChild(b);
        } else if (hStatus.state === 'empty_holdings') {
          const b = buildBanner(
            'info',
            t("พอร์ตส่วนตัวไม่มีหุ้นถือครองในขณะนี้"),
            'snapshot #' + (hStatus.snapshot_id || '-') + " " + t("ไม่พบหุ้นคงเหลือหลังหักส่วนที่กันไว้ให้ระบบอัตโนมัติ (Muse LIVE)")
          );
          setTestId(b, 'pn-holdings-status-banner');
          root.appendChild(b);
        } else if (hStatus.freshness === 'stale') {
          const b = buildBanner(
            'warn',
            t("คำเตือน: ข้อมูลพอร์ตส่วนตัวเก่ากว่า") + " " + (hStatus.stale_threshold_hours || 48) + " " + t("ชั่วโมง"),
            'snapshot #' + (hStatus.snapshot_id || '-') + " " + t("บันทึกล่าสุดเมื่อ") + " " + formatBkkDateTime(hStatus.holdings_as_of)
          );
          setTestId(b, 'pn-stale-holdings-banner');
          root.appendChild(b);
        }
      }

      const dig = this.digestData.digest;
      const newSyms = Array.isArray(this.digestData.new_symbols_in_latest_snapshot)
        ? this.digestData.new_symbols_in_latest_snapshot
        : [];
      if (dig && !dig.matches_latest_snapshot) {
        const b = buildBanner(
          'warn',
          t("รายงานนี้ตรวจจาก snapshot เก่า (#") + dig.snapshot_id + ')',
          t("พอร์ตล่าสุดคือ snapshot #") +
            (dig.latest_snapshot_id || '-') +
            (newSyms.length ? " " + t("· หุ้นใหม่ที่ยังไม่รวมในรายงานนี้:") + " " + newSyms.join(', ') : '')
        );
        setTestId(b, 'pn-snapshot-mismatch-banner');
        root.appendChild(b);
      }

      const st = this.digestData.status;
      const filings = isEdgarDigest(dig);
      if (st === 'not_checked' || !this.digestData.has_digest) {
        let yesterdayBtn = null;
        if (this.selectedDate === getTodayBkkDateStr()) {
          yesterdayBtn = el('button', 'pn-btn', t('ดูรายงานเมื่อวาน'));
          yesterdayBtn.type = 'button';
          setTestId(yesterdayBtn, 'pn-yesterday-report-btn');
          yesterdayBtn.addEventListener('click', () => this.setDate(shiftDateStr(this.selectedDate, -1)));
        }
        const b = buildBanner(
          'info',
          t('ยังไม่ได้ตรวจข่าวสำหรับวันที่ {0}', this.digestData.report_date),
          t('ยังไม่มีรายงานสำหรับวันที่เลือก เมื่อเปิด worker รายวัน รายงานเช้า 07:00 จะเก็บข่าวของวันก่อนหน้า'),
          yesterdayBtn
        );
        setTestId(b, 'pn-digest-status-banner');
        root.appendChild(b);
      } else if (st === 'failed') {
        const b = buildBanner(
          'danger',
          t("การรวบรวม/ส่งข่าวสำหรับวันที่") + " " + this.digestData.report_date + " " + t("ล้มเหลว"),
          t("agent รายงานความล้มเหลวในการดึงข้อมูล — โปรดดูสาเหตุรายหุ้นด้านล่าง")
        );
        setTestId(b, 'pn-digest-status-banner');
        root.appendChild(b);
      } else if (st === 'partial') {
        const b = buildBanner(
          'warn',
          t("ได้ข่าวบางส่วน (Partial) สำหรับวันที่") + " " + this.digestData.report_date,
          t("บางหุ้นตรวจไม่สำเร็จหรือยังไม่ได้ตรวจ โปรดตรวจสอบสถานะรายหุ้นด้านล่าง")
        );
        setTestId(b, 'pn-digest-status-banner');
        root.appendChild(b);
      } else if (st === 'completed' && (!this.digestData.items || this.digestData.items.length === 0)) {
        const onlyOldNews = (this.digestData.coverage || []).some((row) => row.result === NO_NEW_UPDATES);
        const b = buildBanner(
          'success',
          t(onlyOldNews ? NO_NEW_UPDATES_LABEL : filings ? 'ไม่พบเอกสารสำคัญใน SEC EDGAR' : 'ตรวจครบทุกหุ้นแล้ว — ไม่มีข่าวสำคัญ'),
          onlyOldNews
            ? t('ระบบข้ามข่าวที่เผยแพร่ซ้ำโดยไม่มีข้อมูลใหม่')
            : filings ? t('ตรวจเอกสาร SEC EDGAR ครบตามรายชื่อหุ้นและช่วงเวลาของรายงานแล้ว')
              : t('agent ยืนยันว่าตรวจครบทุกหุ้นใน snapshot #{0} และไม่พบข่าวสำคัญในวันรายงาน', dig ? dig.snapshot_id : '-')
        );
        setTestId(b, 'pn-digest-status-banner');
        root.appendChild(b);
      } else if (st === 'completed') {
        const b = buildBanner(
          'success',
          t("รายงานข่าวครบทุกหุ้นแล้ว"),
          t("พบข่าวที่เกี่ยวข้องกับหุ้นในพอร์ตจำนวน") + " " + (this.digestData.items ? this.digestData.items.length : 0) + " " + t("รายการ (ทุกข่าวติดป้ายยังไม่ยืนยันอัตโนมัติ)")
        );
        setTestId(b, 'pn-digest-status-banner');
        root.appendChild(b);
      }
    }

    _renderCoverage(root) {
      if (!this.digestData || this.loading || this.errorState) return;
      const allCov = Array.isArray(this.digestData.coverage) ? this.digestData.coverage : [];
      const filings = isEdgarDigest(this.digestData.digest);
      const filtered =
        this.selectedSymbolFilter === 'ALL'
          ? allCov
          : allCov.filter((c) => c && c.symbol === this.selectedSymbolFilter);

      const section = el('section', 'pn-section');
      const head = el('div', 'pn-section-head');
      head.appendChild(el('h3', 'pn-section-title', t("ความครอบคลุมรายหุ้น (") + filtered.length + " " + t("รายการ)")));
      section.appendChild(head);

      if (filtered.length === 0) {
        section.appendChild(el('p', 'pn-source-note', t("ไม่มีรายการ coverage สำหรับเงื่อนไขที่เลือก")));
        root.appendChild(section);
        return;
      }

      const list = el('ul', 'pn-coverage-grid');
      setTestId(list, 'pn-coverage-list');
      for (const cov of filtered) {
        const li = el('li', 'pn-coverage-chip');
        const top = el('div', 'pn-coverage-top');
        top.appendChild(el('span', 'pn-coverage-symbol', cov.symbol || '-'));
        const badgeCls =
          cov.result === 'news_found'
            ? 'pn-badge'
            : cov.result === 'checked_no_major_news' || cov.result === NO_NEW_UPDATES
              ? 'pn-badge pn-badge-fresh'
              : cov.result === 'failed'
                ? 'pn-badge pn-badge-danger'
                : 'pn-badge pn-badge-neutral';
        const label = filings && cov.result === 'checked_no_major_news'
          ? 'ไม่พบเอกสารสำคัญ' : COVERAGE_STATUS_LABELS[cov.result] || cov.result;
        top.appendChild(el('span', badgeCls, t(label)));
        li.appendChild(top);
        if (cov.error_summary) {
          li.appendChild(el('p', 'pn-coverage-err', t("สาเหตุ:") + " " + cov.error_summary));
        }
        if (cov.in_latest_snapshot === false) {
          li.appendChild(el('p', 'pn-source-note', t("หุ้นนี้ไม่อยู่ใน snapshot ปัจจุบันแล้ว")));
        }
        list.appendChild(li);
      }
      section.appendChild(list);
      root.appendChild(section);
    }

    _renderNewsFeed(root) {
      if (!this.digestData || this.loading || this.errorState) return;
      const filings = isEdgarDigest(this.digestData.digest);
      const allItems = Array.isArray(this.digestData.items) ? this.digestData.items : [];
      const items =
        this.selectedSymbolFilter === 'ALL'
          ? allItems
          : allItems.filter(
              (it) => it && Array.isArray(it.symbols) && it.symbols.includes(this.selectedSymbolFilter)
            );

      const section = el('section', 'pn-section');
      const head = el('div', 'pn-section-head');
      head.appendChild(el('h3', 'pn-section-title', t(filings ? 'รายการเอกสารประจำวัน ({0} รายการ)' : 'รายการข่าวประจำวัน ({0} รายการ)', items.length)));
      section.appendChild(head);

      if (items.length === 0) {
        const onlyOldNews = (this.digestData.coverage || []).some((row) => row.result === NO_NEW_UPDATES && (
          (this.selectedSymbolFilter === 'ALL' && this.digestData.status === 'completed') ||
          row.symbol === this.selectedSymbolFilter
        ));
        if (onlyOldNews) {
          section.appendChild(el('p', 'pn-source-note', t('ระบบข้ามข่าวที่เผยแพร่ซ้ำโดยไม่มีข้อมูลใหม่')));
        } else if (this.digestData.has_digest && this.digestData.status === 'completed' && this.selectedSymbolFilter === 'ALL') {
          section.appendChild(el('p', 'pn-source-note', t(filings
            ? 'ไม่พบเอกสารสำคัญจาก SEC EDGAR ในวันที่เลือก'
            : 'agent รายงานว่าตรวจครบแล้วและไม่มีข่าวสำคัญในวันที่เลือก')));
        } else if (this.selectedSymbolFilter !== 'ALL') {
          section.appendChild(el('p', 'pn-source-note', t(filings ? 'ไม่พบรายการเอกสารสำหรับหุ้น {0} ในวันที่เลือก'
            : 'ไม่พบรายการข่าวสำหรับหุ้น {0} ในวันที่เลือก', this.selectedSymbolFilter)));
        } else {
          section.appendChild(el('p', 'pn-source-note', t(filings ? 'ยังไม่มีรายการเอกสารในวันที่เลือก' : 'ยังไม่มีรายการข่าวในวันที่เลือก')));
        }
        root.appendChild(section);
        return;
      }

      const ul = el('ul', 'pn-news-list');
      setTestId(ul, 'pn-news-list');

      for (const item of items) {
        const card = el('li', 'pn-card');
        card.setAttribute('data-news-position', String(item.position_index));
        const top = el('div', 'pn-card-top');
        for (const sym of item.symbols || []) {
          top.appendChild(el('span', 'pn-symbol-pill', sym));
        }
        top.appendChild(
          el('span', 'pn-badge pn-badge-neutral', t(CATEGORY_LABELS[item.category] || item.category || "ข่าว"))
        );
        const claimCls =
          item.claim_status === 'conflicting'
            ? 'pn-badge pn-badge-danger'
            : item.claim_status === 'unconfirmed'
              ? 'pn-badge pn-badge-stale'
              : 'pn-badge';
        top.appendChild(
          el('span', claimCls, t(CLAIM_STATUS_LABELS[item.claim_status] || item.claim_status || CLAIM_STATUS_LABELS.reported))
        );
        top.appendChild(el('span', 'pn-badge pn-badge-neutral', t("agent รายงาน · ยังไม่ยืนยันอัตโนมัติ")));
        if (item.is_updated_news) {
          top.appendChild(el('span', 'pn-badge pn-badge-stale', t("ข่าวอัปเดต")));
        }
        if (item.is_time_unknown) {
          top.appendChild(el('span', 'pn-badge pn-badge-neutral', t("เวลาเผยแพร่ไม่ทราบ")));
        }
        card.appendChild(top);

        card.appendChild(el('h4', 'pn-card-headline', item.headline || ''));
        card.appendChild(el('p', 'pn-card-summary', item.summary_th || ''));
        card.appendChild(el('p', 'pn-card-context', t("เกี่ยวกับพอร์ต:") + " " + (item.portfolio_context_th || '')));
        const previous = item.previous_news;
        if (item.is_updated_news && previous) {
          if (item.news_event?.material_fact) {
            card.appendChild(el('p', 'pn-card-context', t('ข้อมูลที่เพิ่มขึ้น · {0}', item.news_event.material_fact)));
          }
          const original = el('button', 'pn-btn', t('ดูข่าวเดิมวันที่ {0}', previous.report_date));
          original.type = 'button';
          setTestId(original, 'pn-original-news-btn');
          original.addEventListener('click', async () => {
            if (await this.setDate(previous.report_date, { revision: previous.revision })
                && Number.isInteger(previous.position_index)) {
              const target = this.container.querySelector?.('[data-news-position="' + previous.position_index + '"]');
              target?.scrollIntoView?.({ block: 'nearest' });
            }
          });
          card.appendChild(original);
        }

        const srcList = el('ul', 'pn-source-list');
        for (const s of item.sources || []) {
          const sLi = el('li', 'pn-source-item');
          const pubName = s && s.publisher ? s.publisher : t("แหล่งข่าวต้นทาง");
          if (s && isSafeHttpsUrl(s.url)) {
            const link = el('a', 'pn-source-link', "" + pubName + " " + t("— อ่านต้นทาง"));
            link.href = s.url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            sLi.appendChild(link);
          } else {
            sLi.appendChild(
              el('span', 'pn-unsafe-url', t("ลิงก์ต้นทางถูกบล็อกเนื่องจากไม่ผ่านเกณฑ์ความปลอดภัย HTTPS (") + pubName + ')')
            );
          }
          const pubTimeText = s && s.published_at ? formatBkkDateTime(s.published_at) : t("เวลาเผยแพร่ไม่ทราบ");
          sLi.appendChild(el('span', 'pn-source-note', pubTimeText));
          srcList.appendChild(sLi);
        }
        card.appendChild(srcList);

        const footer = el('div', 'pn-card-footer');
        if (item.is_updated_news && item.updated_at) {
          footer.appendChild(el('span', '', t("อัปเดตล่าสุด:") + " " + formatBkkDateTime(item.updated_at)));
        }
        if (item.published_at) {
          footer.appendChild(el('span', '', t("เผยแพร่:") + " " + formatBkkDateTime(item.published_at)));
        } else {
          footer.appendChild(el('span', '', t("เผยแพร่: ไม่ทราบเวลาเผยแพร่")));
        }
        footer.appendChild(el('span', '', t("ผู้ส่งตรวจพบเมื่อ:") + " " + formatBkkDateTime(item.observed_at)));
        card.appendChild(footer);
        ul.appendChild(card);
      }

      section.appendChild(ul);
      root.appendChild(section);
    }

    _renderTokensSection(root) {
      if (this.principalRole !== 'HUMAN') return;
      if (typeof this.provider.listTokens !== 'function' && typeof this.provider.issueToken !== 'function') {
        return;
      }

      const section = el('section', 'pn-token-box');
      setTestId(section, 'pn-tokens-section');
      section.appendChild(
        el('h3', 'pn-section-title', t("การจัดการ Scoped Capability Token สำหรับ External Agent (Owner Only)"))
      );
      section.appendChild(
        el(
          'p',
          'pn-source-note',
          t("Token แบบ pn_ ใช้ได้เฉพาะอ่านพอร์ตส่วนตัว/ส่งข่าวรายวันตาม scope ที่อนุญาตเท่านั้น — ใช้เทรด สั่งคำสั่ง Muse หรือเข้า Vault/Journal เดิมไม่ได้ (ต้องการ Action Session 15 นาทีในการสร้าง/เพิกถอน)")
        )
      );

      if (this.tokenStatusMsg) {
        section.appendChild(buildBanner(this.tokenStatusMsg.kind, this.tokenStatusMsg.text));
      }

      if (this.issuedSecret) {
        const alert = el('div', 'pn-secret-alert');
        setTestId(alert, 'pn-issued-secret-box');
        alert.appendChild(
          el(
            'strong',
            '',
            t("Token ลับที่เพิ่งสร้าง (แสดงครั้งเดียวในหน่วยความจำเท่านั้น — ซ่อนเป็นค่าเริ่มต้นเพื่อความปลอดภัย)")
          )
        );
        const code = el(
          'div',
          'pn-secret-code',
          this.issuedSecretVisible ? this.issuedSecret : maskSecretValue(this.issuedSecret)
        );
        setTestId(code, 'pn-issued-secret-value');
        alert.appendChild(code);

        const btnRow = el('div', 'pn-control-group');
        const toggleBtn = el('button', 'pn-btn', this.issuedSecretVisible ? t("ซ่อน Token") : t("แสดง Token"));
        toggleBtn.type = 'button';
        setTestId(toggleBtn, 'pn-token-reveal-btn');
        toggleBtn.addEventListener('click', () => {
          this.issuedSecretVisible = !this.issuedSecretVisible;
          this.render();
        });
        btnRow.appendChild(toggleBtn);

        const copyBtn = el('button', 'pn-btn', t("คัดลอก Token"));
        copyBtn.type = 'button';
        setTestId(copyBtn, 'pn-token-copy-btn');
        copyBtn.addEventListener('click', () => {
          if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            navigator.clipboard.writeText(this.issuedSecret).catch(() => {});
          }
        });
        btnRow.appendChild(copyBtn);

        const clearBtn = el('button', 'pn-btn pn-btn-danger', t("ปิดและล้างออกจากหน้าจอ"));
        clearBtn.type = 'button';
        setTestId(clearBtn, 'pn-token-clear-btn');
        clearBtn.addEventListener('click', () => this.clearIssuedSecret());
        btnRow.appendChild(clearBtn);

        alert.appendChild(btnRow);
        section.appendChild(alert);
      }

      if (typeof this.provider.issueToken === 'function') {
        const form = el('div', 'pn-token-form');

        const labelCol = el('div', 'pn-field-col');
        const labelLbl = el('label', 'pn-label', t("ชื่อเรียก Agent / งาน"));
        const labelInput = el('input', 'pn-input');
        labelInput.type = 'text';
        labelInput.id = 'pn-token-label-input';
        labelInput.placeholder = t("เช่น daily-news-agent");
        labelInput.value = this.tokenDraftLabel;
        labelLbl.setAttribute('for', labelInput.id);
        setTestId(labelInput, 'pn-token-label');
        labelInput.addEventListener('input', (ev) => {
          this.tokenDraftLabel = ev && ev.target ? ev.target.value : '';
        });
        labelCol.appendChild(labelLbl);
        labelCol.appendChild(labelInput);
        form.appendChild(labelCol);

        const ttlCol = el('div', 'pn-field-col');
        const ttlLbl = el('label', 'pn-label', t("อายุ (วัน · สูงสุด 30)"));
        const ttlInput = el('input', 'pn-input');
        ttlInput.type = 'number';
        ttlInput.id = 'pn-token-ttl-input';
        ttlInput.min = '1';
        ttlInput.max = '30';
        ttlInput.value = this.tokenDraftTtl;
        ttlLbl.setAttribute('for', ttlInput.id);
        setTestId(ttlInput, 'pn-token-ttl');
        ttlInput.addEventListener('input', (ev) => {
          this.tokenDraftTtl = ev && ev.target ? ev.target.value : '7';
        });
        ttlCol.appendChild(ttlLbl);
        ttlCol.appendChild(ttlInput);
        form.appendChild(ttlCol);

        const issueBtn = el(
          'button',
          'pn-btn pn-btn-primary',
          this.tokenActionBusy ? t("กำลังออก Token...") : t("ออก Scoped Token")
        );
        issueBtn.type = 'button';
        issueBtn.disabled = Boolean(this.tokenActionBusy);
        setTestId(issueBtn, 'pn-issue-token-btn');
        issueBtn.addEventListener('click', () => this.handleIssueToken());
        form.appendChild(issueBtn);

        section.appendChild(form);

        const scopesRow = el('div', 'pn-scopes-group');
        for (const scopeKey of ['holdings:read', 'news:read', 'news:write']) {
          const chkLbl = el('label', 'pn-checkbox-label');
          const chk = el('input', '');
          chk.type = 'checkbox';
          chk.checked = this.tokenDraftScopes.has(scopeKey);
          setTestId(chk, 'pn-scope-' + scopeKey.replace(':', '-'));
          chk.addEventListener('change', (ev) => {
            if (ev && ev.target && ev.target.checked) this.tokenDraftScopes.add(scopeKey);
            else this.tokenDraftScopes.delete(scopeKey);
          });
          chkLbl.appendChild(chk);
          chkLbl.appendChild(el('span', '', scopeKey));
          scopesRow.appendChild(chkLbl);
        }
        section.appendChild(scopesRow);
      }

      if (this.tokensList.length > 0) {
        const tList = el('ul', 'pn-token-list');
        setTestId(tList, 'pn-token-list');
        for (const tok of this.tokensList) {
          const row = el('li', 'pn-token-row');
          const info = el('div', 'pn-banner-body');
          info.appendChild(
            el(
              'strong',
              '',
              (tok.label || '-') + ' (' + (tok.token_prefix || 'pn_...') + t(") · สถานะ:") + " " + (tok.status || '-')
            )
          );
          info.appendChild(
            el(
              'span',
              'pn-source-note',
              'scopes: ' +
                (Array.isArray(tok.scopes) ? tok.scopes.join(', ') : '-') +
                " " + t("· หมดอายุ:") + " " +
                formatBkkDateTime(tok.expires_at)
            )
          );
          row.appendChild(info);

          if (tok.status === 'active' && typeof this.provider.revokeToken === 'function') {
            const revBtn = el('button', 'pn-btn pn-btn-danger', t("เพิกถอน"));
            revBtn.type = 'button';
            revBtn.disabled = Boolean(this.tokenActionBusy);
            setTestId(revBtn, 'pn-revoke-token-' + tok.token_id);
            revBtn.addEventListener('click', () => this.handleRevokeToken(tok.token_id));
            row.appendChild(revBtn);
          }
          tList.appendChild(row);
        }
        section.appendChild(tList);
      }

      const details = el('details', '');
      const summary = el('summary', 'pn-source-note', t("ตัวอย่างคำสั่งสำหรับ External Agent (ใช้ placeholder เท่านั้น)"));
      details.appendChild(summary);
      const pre = el(
        'pre',
        'pn-curl-pre',
        t("# 1) อ่านหุ้นพอร์ตส่วนตัว (ใช้ holdings:read)") + "\n" +
          'curl -sS -H "Authorization: Bearer <PN_NEWS_TOKEN>" "<API_BASE>/api/portfolio-news/holdings"\n\n' +
          t("# 2) ส่งรายงานข่าวรายวัน (ใช้ news:write)") + "\n" +
          'curl -sS -X POST -H "Authorization: Bearer <PN_NEWS_TOKEN>" -H "Content-Type: application/json" \\\n' +
          '  --data-binary @digest.json "<API_BASE>/api/portfolio-news/digests"'
      );
      setTestId(pre, 'pn-curl-quickstart');
      details.appendChild(pre);
      section.appendChild(details);

      root.appendChild(section);
    }

    render() {
      if (this.destroyed || !this.root) return;
      const active = this.root.ownerDocument?.activeElement;
      const controls = active?.closest('.pn-controls');
      const focusedControlId = controls && this.root.contains(controls)
        ? active.getAttribute('data-testid')
        : null;
      clearNode(this.root);

      this._renderHeader(this.root);

      if (this.principalRole === 'PUBLIC') {
        const loginBtn = this.onRequireLogin ? el('button', 'pn-btn pn-btn-primary', t("เข้าสู่ระบบเจ้าของพอร์ต")) : null;
        if (loginBtn) {
          loginBtn.type = 'button';
          setTestId(loginBtn, 'pn-login-btn');
          loginBtn.addEventListener('click', () => this.onRequireLogin());
        }
        const b = buildBanner(
          'info',
          t("กรุณาเข้าสู่ระบบเพื่อดูข่าวหุ้นในพอร์ตส่วนตัว"),
          t("ข่าวหุ้นในพอร์ตอ่านข้อมูลจากพอร์ตส่วนตัวที่ sync เก็บไว้ จึงจำกัดสิทธิ์เฉพาะเจ้าของพอร์ตเท่านั้น"),
          loginBtn
        );
        setTestId(b, 'pn-public-gate-banner');
        this.root.appendChild(b);
        return;
      }

      if (this.principalRole === 'MUSE') {
        const b = buildBanner(
          'warn',
          t("จำกัดสิทธิ์: Muse Agent Desk ไม่สามารถดูข่าวพอร์ตส่วนตัวได้"),
          t("ข่าวหุ้นในพอร์ต V1 เปิดเฉพาะ Owner HUMAN เท่านั้น — หากต้องการดูประวัติการทำงานของ Muse โปรดกดปุ่ม \"ประวัติการทำงานของ agent\" ด้านบน")
        );
        setTestId(b, 'pn-muse-restricted-banner');
        this.root.appendChild(b);
        return;
      }

      this._renderControls(this.root);
      this._renderStatusBanners(this.root);
      this._renderCoverage(this.root);
      this._renderNewsFeed(this.root);
      this._renderTokensSection(this.root);

      if (focusedControlId) {
        const replacement = Array.from(this.root.querySelectorAll('.pn-controls [data-testid]'))
          .find(control => control.getAttribute('data-testid') === focusedControlId);
        replacement?.focus({ preventScroll: true });
      }
    }

    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      this.sessionEpoch++;
      this.loadToken++;
      this.tokenLoadSerial++;
      this._abortPendingReads();
      this._abortPendingTokens();
      this.issuedSecret = null;
      this.digestData = null;
      this.holdingsData = null;
      this.tokensList = [];
      clearNode(this.container);
      this.root = null;
    }
  }

  global.PortfolioNewsPanel = PortfolioNewsPanel;
  global.__PortfolioNewsHelpers = {
    isSafeHttpsUrl,
    getTodayBkkDateStr,
    shiftDateStr,
    formatBkkDateTime,
    maskSecretValue,
  };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
      PortfolioNewsPanel,
      isSafeHttpsUrl,
      getTodayBkkDateStr,
      shiftDateStr,
      formatBkkDateTime,
      maskSecretValue,
    };
  }
})(typeof window !== 'undefined' ? window : globalThis);
