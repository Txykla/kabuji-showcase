const dashboardSession = {
    data() {
        return {
            authRole: 'PUBLIC', // 'PUBLIC' | 'HUMAN',
            ownerAuthenticated: false,
            guestNotice: '',
            ownerProfile: null,
            ownerSessionId: '',
            ownerAuthSerial: 0,
            ownerActionSerial: 0,
            csrfToken: '',
            sessionTimeoutAlert: false,
            actionToken: '',
            actionExpiresAt: 0,
            idleExpiresAt: 0,
            lastKeepaliveSentAt: 0,
            readExpiresAt: 0,
            sessionNow: Date.now(),
            boundTouchActivity: null,
            lastActivityRecorded: Date.now(),
            sessionCheckInterval: null,
            showLoginModal: false,
            showPassword: false,
            loginInputToken: '',
            loginError: '',
            loginLoading: false,
            vaultInfo: {
                using_default_master_key: false,
                credentials: {}
            },
            newMasterPassword: '',
            newMuseToken: '',
            newHookToken: '',
            showVaultPlain: false
        };
    },
    computed: {
        actionSessionActive() { return !!this.actionToken && this.actionExpiresAt > this.sessionNow; },
        actionSecondsLeft() { return Math.max(0, Math.ceil((this.actionExpiresAt - this.sessionNow) / 1000)); },
        actionTimeLabel() { return `${Math.floor(this.actionSecondsLeft / 60)}:${String(this.actionSecondsLeft % 60).padStart(2, '0')}`; },
        isReadOnly() {
            return this.authRole !== 'HUMAN';
        }
    },
    methods: {
        buildSafeDashboardNext() {
            const rawPath = (typeof window !== 'undefined' && window.location && typeof window.location.pathname === 'string') ? window.location.pathname : '/dashboard/';
            const rawSearch = (typeof window !== 'undefined' && window.location && typeof window.location.search === 'string') ? window.location.search : '';
            let safePath = /^\/dashboard(?:\/[a-zA-Z0-9._-]*)*\/?$/.test(rawPath) && !rawPath.includes('..') ? rawPath : '/dashboard/';
            if (safePath === '/dashboard') safePath = '/dashboard/';
            const queryBody = rawSearch.startsWith('?') ? rawSearch.slice(1) : '';
            const safeQuery = queryBody && /^[a-zA-Z0-9_=&%.-]{1,200}$/.test(queryBody) ? `?${queryBody}` : '';
            return safePath + safeQuery;
        },
        redirectToOwnerLogin(params = {}) {
            if (typeof window === 'undefined' || !window.location || typeof window.location.assign !== 'function') return;
            if (!window.location.origin || !window.location.origin.startsWith('http')) return;
            const parts = ['next=' + encodeURIComponent(params.next || this.buildSafeDashboardNext())];
            if (params.error) parts.push('error=' + encodeURIComponent(String(params.error)));
            if (params.logged_out) parts.push('logged_out=' + encodeURIComponent(String(params.logged_out)));
            window.location.assign('/login?' + parts.join('&'));
        },
        clearLegacyAuthStorage() {
            for (const key of ['webull_auth_token', 'webull_auth_remember', 'webull_last_activity']) {
                try { if (typeof localStorage !== 'undefined') localStorage.removeItem(key); } catch (_) {}
            }
            for (const key of ['webull_auth_session', 'webull_action_token', 'webull_action_expires', 'webull_last_activity']) {
                try { if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(key); } catch (_) {}
            }
        },
        _resetPrivateSessionState(dueToTimeout = false) {
            this.ownerAuthSerial++;
            this.ownerActionSerial++;
            this.clearCapitalLedger();
            this.clearAgentLiveOrders();
            this.actionToken = '';
            this.actionExpiresAt = 0;
            this.readExpiresAt = 0;
            this.idleExpiresAt = 0;
            this.lastKeepaliveSentAt = 0;
            this.ownerAuthenticated = false;
            this.guestNotice = dueToTimeout ? 'เซสชันหมดอายุ เลือกฟีเจอร์เพื่อเข้าสู่ระบบอีกครั้ง' : '';
            this.ownerProfile = null;
            this.ownerSessionId = '';
            this.csrfToken = '';
            this.authRole = 'PUBLIC';
            this.summary = { total_market_value: 0, total_cash_balance: 0, total_unrealized_pnl: 0 };
            this.holdings = [];
            this.holdingsSearchQuery = '';
            this.rawNavData = [];
            this.navTimeframes = {};
            this.allocationThemes = {};
            this.selectedAllocationTheme = null;
            this.leadersData = null;
            this.portfolioLoadSerial++;
            this.navLoadSerial++;
            this.leadersLoadSerial++;
            this.loadingLeaders = false;
            this.leadersLoadError = '';
            this.publicAiStatus = null;
            this.publicStatusPhase = 'idle';
            this.vaultInfo = { using_default_master_key: null, credentials: {} };
            this.newMasterPassword = '';
            this.newMuseToken = '';
            this.newHookToken = '';
            this.showLoginModal = false;
            this.loginLoading = false;
            this.loginInputToken = '';
            this.loginError = '';
            this.showNewPortfolioModal = false;
            this.newPortfolioForm = { name: '', initial_cash_usd: 10000, max_positions: 10, max_order_usd: 500, max_drawdown_pct: 0 };
            this.newAlert = { symbol: '', condition: '>=', price: null, note: '' };
            this.batchList = [];
            this.showBatchConfirmModal = false;
            this.batchConfirmText = '';
            this.batchResult = null;
            this.selectedThemeToTrade = '';
            this.tvSymbol = 'META';
            this.tvSymbolChosen = false;
            this.tvChartOpen = false;
            this.closeTvSymbolPicker();
            this.selectedMusePortfolio = this.initialPortfolio;
            this.resetMuseView();
            for (const chart of [pieChartInstance, navChartInstance, museEquityChartInstance]) {
                if (chart) chart.destroy();
            }
            pieChartInstance = navChartInstance = museEquityChartInstance = null;
            this.musePortfoliosList = dashboardAi.data(this.workspaceMode).musePortfoliosList;
            this.museLoadSerial++;
            this.museListSerial++;
            this.publicStatusSerial++;
            this.isLoadingMuse = false;
            this.currentTab = this.isPlayground ? 'muse' : 'overview';
            this.journalSubView = this.isPlayground ? 'agent_journal' : 'news';
            this.activeTab = 'personal';
            if (this.researchJournalPanel) {
                this.researchJournalPanel.setPortfolio(null);
            }
            this.portfolioNewsPanel?.clearSessionData();
            this.sessionTimeoutAlert = !!dueToTimeout;
        },
        getAuthHeaders(pf = null) {
            const targetPf = pf || this.selectedMusePortfolio || 'main';
            return {
                "Content-Type": "application/json",
                "X-Muse-Portfolio": targetPf
            };
        },
        getRoleBadgeClass() {
            if (this.ownerAuthenticated && this.authRole === 'HUMAN') return 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30';
            return 'bg-amber-500/20 text-amber-400 border border-amber-500/30';
        },
        getRoleBadgeText() {
            if (this.ownerAuthenticated && this.authRole === 'HUMAN') {
                const who = this.ownerProfile?.display_name || this.ownerProfile?.email_masked || 'Owner';
                return uiText("OWNER · {0}", who);
            }
            return uiText("ต้องเข้าสู่ระบบ");
        },
        async checkInitialAuth(options = {}) {
            const authSerial = ++this.ownerAuthSerial;
            this.clearLegacyAuthStorage();
            try {
                const res = await fetch(`${this.getApiBase()}/auth/me`, {
                    method: 'GET',
                    credentials: 'same-origin',
                    cache: 'no-store'
                });
                if (authSerial !== this.ownerAuthSerial) return false;
                if (!res.ok) {
                    this._resetPrivateSessionState(false);
                    if (options.redirectOnFail !== false) {
                        this.redirectToOwnerLogin(res.status === 401 ? {} : { error: 'expired' });
                    }
                    return false;
                }
                const data = await res.json();
                if (authSerial !== this.ownerAuthSerial) return false;
                if (!data || !data.authenticated || !data.owner) {
                    this._resetPrivateSessionState(false);
                    if (options.redirectOnFail !== false) {
                        this.redirectToOwnerLogin({});
                    }
                    return false;
                }
                const prevSessionId = this.ownerSessionId;
                if (prevSessionId && prevSessionId !== data.session?.session_id) {
                    this.clearCapitalLedger();
                    this.clearAgentLiveOrders();
                    this.resetMuseView();
                    this.portfolioNewsPanel?.clearSessionData();
                }
                this.authRole = 'HUMAN';
                this.ownerAuthenticated = true;
                this.ownerProfile = data.owner;
                this.ownerSessionId = data.session?.session_id || 'ows';
                this.csrfToken = data.csrf_token || '';
                this.readExpiresAt = Date.parse(data.session?.expires_at) || 0;
                this.idleExpiresAt = Date.parse(data.session?.idle_expires_at) || 0;
                if (!(prevSessionId && prevSessionId === this.ownerSessionId && data.session?.action_unlocked && this.actionToken && this.actionExpiresAt > Date.now())) {
                    this.actionToken = '';
                    this.actionExpiresAt = 0;
                }
                this.sessionTimeoutAlert = false;
                this.checkSessionClock();
                this.syncPortfolioNewsAuth();
                return true;
            } catch (_) {
                if (authSerial !== this.ownerAuthSerial) return false;
                this._resetPrivateSessionState(false);
                return false;
            }
        },
        async touchOwnerKeepalive() {
            if (!this.ownerAuthenticated || !this.csrfToken) return;
            const now = Date.now();
            if (now - this.lastKeepaliveSentAt < 60000) return;
            this.lastKeepaliveSentAt = now;
            const sessionId = this.ownerSessionId;
            try {
                const res = await fetch(`${this.getApiBase()}/auth/keepalive`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': this.csrfToken
                    }
                });
                if (res.status === 401) {
                    if (this.ownerAuthenticated && sessionId === this.ownerSessionId) this.logout(true);
                    return;
                }
                if (!res.ok) return;
                const data = await res.json();
                if (!this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;
                const sessionInfo = data.session || data;
                if (sessionInfo.idle_expires_at) this.idleExpiresAt = Date.parse(sessionInfo.idle_expires_at) || this.idleExpiresAt;
                if (sessionInfo.expires_at) this.readExpiresAt = Date.parse(sessionInfo.expires_at) || this.readExpiresAt;
            } catch (_) {
                // Do not drop transient network hiccups aggressively; session clock & subsequent requests decide.
            }
        },
        checkSessionClock() {
            this.sessionNow = Date.now();
            if (this.actionExpiresAt && this.sessionNow >= this.actionExpiresAt) {
                this.actionToken = '';
                this.actionExpiresAt = 0;
                this.vaultInfo = { using_default_master_key: null, credentials: {} };
                this.sessionTimeoutAlert = true;
                if (this.portfolioNewsPanel) {
                    this.portfolioNewsPanel.setAuthContext({
                        principalRole: this.authRole,
                        hasActionSession: this.actionSessionActive,
                        apiBaseForDocs: this.getApiBase(),
                    });
                }
            }
            const limits = [this.readExpiresAt, this.idleExpiresAt].filter(x => Number.isFinite(x) && x > 0);
            if (limits.length && this.sessionNow >= Math.min(...limits) && this.ownerAuthenticated) {
                this.logout(true);
            }
        },
        requireActionSession() {
            this.checkSessionClock();
            if (!this.ownerAuthenticated || this.authRole !== 'HUMAN') {
                this.redirectToOwnerLogin();
                return false;
            }
            if (this.actionSessionActive) return true;
            this.openLoginModal();
            this.loginError = "ยืนยันรหัส Master Key เพื่อเปิดสิทธิ์ทำรายการ 15 นาที แล้วกดทำรายการอีกครั้ง";
            return false;
        },
        getActionHeaders(pf = null) {
            const headers = {
                'Content-Type': 'application/json',
                'X-Muse-Portfolio': this.currentInternalPortfolio(pf)
            };
            if (this.csrfToken) headers['X-CSRF-Token'] = this.csrfToken;
            if (this.actionToken) headers['X-Owner-Action-Token'] = this.actionToken;
            return headers;
        },
        handleMutation401(detail = '') {
            const msg = typeof detail === 'string' ? detail : '';
            if (msg.toLowerCase().includes('action')) {
                this.actionToken = '';
                this.actionExpiresAt = 0;
                this.vaultInfo = { using_default_master_key: null, credentials: {} };
                this.syncPortfolioNewsAuth();
                this.sessionTimeoutAlert = true;
                this.openLoginModal();
                this.loginError = "สิทธิ์ทำรายการหมดอายุหรือถูกเพิกถอน กรุณายืนยันรหัส Master Key อีกครั้ง";
                return;
            }
            this.logout(true);
        },
        openLoginModal() {
            if (!this.ownerAuthenticated) { this.redirectToOwnerLogin(); return; }
            this.loginInputToken = '';
            this.loginError = '';
            this.loginLoading = false;
            this.showLoginModal = true;
            this.$nextTick(() => this.$refs?.loginKeyInput?.focus());
        },
        async submitActionUnlock() {
            if (!this.loginInputToken || this.loginLoading || !this.ownerAuthenticated) return;
            const sessionId = this.ownerSessionId;
            const actionSerial = ++this.ownerActionSerial;
            this.loginLoading = true;
            this.loginError = '';
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (this.csrfToken) headers['X-CSRF-Token'] = this.csrfToken;
                const res = await fetch(`${this.getApiBase()}/auth/action-unlock`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify({ secret: this.loginInputToken.trim() })
                });
                const data = await res.json().catch(() => ({}));
                if (actionSerial !== this.ownerActionSerial || !this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;
                const detailText = typeof data?.detail === 'string' ? data.detail.toLowerCase() : '';
                const isWrongMasterKey = res.status === 401 && detailText.includes('master human secret');
                if (res.status === 401 && !isWrongMasterKey) {
                    this.showLoginModal = false;
                    this.logout(true);
                    return;
                }
                if (!res.ok || !data.action_token) {
                    this.loginError = res.status === 429
                        ? uiText("พยายามยืนยันรหัสเกินจำนวนครั้ง กรุณารอสักครู่")
                        : uiText("รหัส Master Key ไม่ถูกต้อง กรุณาตรวจสอบอีกครั้ง");
                    return;
                }
                this.authRole = 'HUMAN';
                this.ownerAuthenticated = true;
                this.actionToken = data.action_token || '';
                this.actionExpiresAt = Date.parse(data.action_expires_at) || 0;
                if (data.csrf_token) this.csrfToken = data.csrf_token;
                this.sessionNow = Date.now();
                this.loginInputToken = '';
                this.sessionTimeoutAlert = false;
                this.showLoginModal = false;
                if (this.researchJournalPanel) this.researchJournalPanel.setPortfolio(this.selectedMusePortfolio);
                if (this.portfolioNewsPanel) {
                    this.portfolioNewsPanel.setAuthContext({
                        principalRole: this.authRole,
                        hasActionSession: this.actionSessionActive,
                        apiBaseForDocs: this.getApiBase(),
                    });
                    if (this.currentTab === 'journal' && this.journalSubView === 'news' && this.authRole === 'HUMAN') {
                        this.portfolioNewsPanel.refresh();
                    }
                }
                await this.loadMuseData();
            } catch (_) {
                if (actionSerial === this.ownerActionSerial && this.ownerAuthenticated && sessionId === this.ownerSessionId) this.loginError = "เชื่อมต่อไม่สำเร็จ กรุณาลองใหม่";
            } finally { if (actionSerial === this.ownerActionSerial && sessionId === this.ownerSessionId) this.loginLoading = false; }
        },
        async lockActionSession() {
            this.ownerActionSerial++;
            this.loginLoading = false;
            this.actionToken = '';
            this.actionExpiresAt = 0;
            this.vaultInfo = { using_default_master_key: null, credentials: {} };
            this.syncPortfolioNewsAuth();
            if (!this.ownerAuthenticated) return;
            try {
                await fetch(`${this.getApiBase()}/auth/action-lock`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.csrfToken ? { 'X-CSRF-Token': this.csrfToken } : {}
                });
            } catch (_) {}
        },
        logout(dueToTimeout = false, options = {}) {
            const csrf = this.csrfToken;
            this._resetPrivateSessionState(dueToTimeout);
            this.clearLegacyAuthStorage();
            try {
                fetch(`${this.getApiBase()}/auth/logout`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: csrf ? { 'X-CSRF-Token': csrf } : {}
                }).catch(() => {});
            } catch (_) {}
            if (!dueToTimeout) this.guestNotice = "ออกจากระบบแล้ว ข้อมูลบัญชีถูกล็อก";
            if (options.redirect === true) {
                this.redirectToOwnerLogin(dueToTimeout ? { error: 'expired' } : { logged_out: '1' });
            }
        },
        async loadVaultStatus() {
            if (!this.requireActionSession()) return;
            const sessionId = this.ownerSessionId, actionToken = this.actionToken;
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/vault-status`, {
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    cache: 'no-store'
                });
                const data = await res.json();
                if (!this.ownerAuthenticated || sessionId !== this.ownerSessionId || actionToken !== this.actionToken) return;
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok) this.vaultInfo = data;
            } catch (err) {
                console.warn("loadVaultStatus failed:", err);
            }
        },
        generateRandomSecret(target) {
            const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%^&*';
            const arr = new Uint32Array(20);
            window.crypto.getRandomValues(arr);
            let out = target === 'HUMAN_MASTER' ? 'Suppakla#' : (target === 'MUSE_TRADER' ? 'muse-trd-' : 'muse-hk-');
            for (let i = 0; i < 16; i++) {
                out += chars[arr[i] % chars.length];
            }
            if (target === 'HUMAN_MASTER') {
                this.newMasterPassword = out;
                this.showVaultPlain = true;
            } else if (target === 'MUSE_TRADER') {
                this.newMuseToken = out;
            } else {
                this.newHookToken = out;
            }
        },
        async updateVaultCredential(target, newSecret) {
            if (!this.requireActionSession()) return;
            const val = (newSecret || '').trim();
            if (val.length < 8) {
                alert(uiText("! รหัสผ่านหรือโทเคนต้องมีความยาวอย่างน้อย 8 ตัวอักษร"));
                return;
            }
            if (!confirm(uiText("ยืนยันการเปลี่ยนและเข้ารหัส {0} ใหม่ลงฐานข้อมูลหรือไม่?\n\nรหัสใหม่ของคุณคือ: {1}\n(กรุณาจดจำหรือคัดลอกเก็บไว้ก่อนกดตกลง)", target, val))) {
                return;
            }
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/update-credentials`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify({ target: target, new_secret: val })
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    if (target === 'HUMAN_MASTER') {
                        this.actionToken = '';
                        this.actionExpiresAt = 0;
                        this.vaultInfo = { using_default_master_key: null, credentials: {} };
                        this.syncPortfolioNewsAuth();
                        this.newMasterPassword = '';
                        this.openLoginModal();
                    } else if (target === 'MUSE_TRADER') {
                        this.newMuseToken = '';
                    } else {
                        this.newHookToken = '';
                    }
                    await this.loadVaultStatus();
                    alert(uiText("เข้ารหัสและบันทึก {0} ลงระบบความปลอดภัยเรียบร้อยแล้ว!", target));
                } else {
                    alert(uiText("! ไม่สามารถเปลี่ยนรหัสได้:") + " " + JSON.stringify(data));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        toggleReadOnly() {
            this.isReadOnly = !this.isReadOnly;
        }
    }
};
