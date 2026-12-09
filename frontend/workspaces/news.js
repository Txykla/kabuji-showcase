const dashboardNews = {
    data() {
        return {
            journalSubView: 'news', // 'news' | 'agent_journal',
            researchJournalPanel: null,
            portfolioNewsPanel: null
        };
    },
    methods: {
        async openBriefingTab() {
            if (!this.ownerAuthenticated || this.authRole === 'PUBLIC') { this.redirectToOwnerLogin(); return; }
            this.currentTab = 'journal';
            this.journalSubView = 'agent_journal';
            this.initResearchJournal();
            if (!this.researchJournalPanel) { this.workspaceNotice = "เปิด Journal ไม่สำเร็จ กรุณาโหลดหน้าใหม่"; return; }
            if (this.researchJournalPanel.portfolio !== this.selectedMusePortfolio) this.researchJournalPanel.setPortfolio(this.selectedMusePortfolio);
            this.researchJournalPanel.showView('briefing');
            await this.$nextTick();
            this.researchJournalPanel.focusCurrentView();
            document.getElementById('research-journal-container')?.scrollIntoView({ block: 'start' });
        },
        async openPortfolioSection(section) {
            if (!this.ownerAuthenticated || this.authRole === 'PUBLIC') { this.redirectToOwnerLogin(); return; }
            const portfolio = this.selectedMusePortfolio;
            this.currentTab = 'muse';
            if (!this.museContextHasData) await this.loadMuseData();
            if (portfolio !== this.selectedMusePortfolio) return;
            await this.$nextTick();
            const target = document.getElementById(section === 'positions' ? 'agent-positions-section' : 'portfolio-orders-section');
            if (target) { target.setAttribute('tabindex', '-1'); target.focus(); target.scrollIntoView({ block: 'start' }); }
        },
        async openJournalOrder(reference) {
            const portfolio = reference && reference.portfolio;
            const orderId = reference && reference.orderId;
            if (portfolio !== this.selectedMusePortfolio || !/^[A-Za-z0-9_.-]{1,128}$/.test(orderId || '') || !this.ownerAuthenticated || this.authRole === 'PUBLIC') return false;
            const epoch = this.museContextEpoch;
            this.journalReturnContext = { portfolio };
            this.currentTab = 'muse';
            this.museOrdersFilter = 'ALL';
            this.focusedOrderId = null;
            if (!this.museContextHasData) await this.loadMuseData();
            else await this.loadMuseOrders(portfolio);
            if (epoch !== this.museContextEpoch || portfolio !== this.selectedMusePortfolio) return false;
            if (!this.museOrders.some(order => order.client_order_id === orderId)) {
                this.workspaceNotice = "ไม่พบคำสั่งนี้ในรายการล่าสุดของพอร์ตที่เลือก (สูงสุด 100 รายการ) หรือโหลดรายการไม่ได้ — กลับไปที่บันทึกเพื่อตรวจ reference ได้";
                return false;
            }
            this.focusedOrderId = orderId;
            this.workspaceNotice = uiText('กำลังดูคำสั่ง {0} ในพอร์ต {1}', orderId, portfolio);
            await this.$nextTick();
            if (epoch !== this.museContextEpoch) return false;
            const row = document.querySelector('[data-order-id="' + orderId + '"]');
            if (row) { row.setAttribute('tabindex', '-1'); row.focus(); row.scrollIntoView({ block: 'center' }); }
            return true;
        },
        returnToJournal() {
            if (!this.journalReturnContext || this.journalReturnContext.portfolio !== this.selectedMusePortfolio) return;
            this.currentTab = 'journal';
            this.journalSubView = 'agent_journal';
            this.$nextTick(() => this.researchJournalPanel && this.researchJournalPanel.focusCurrentView());
        },
        initResearchJournal() {
            if (typeof ResearchJournalPanel === 'undefined') return;
            const container = document.getElementById('research-journal-container');
            if (!container) return;
            if (this.researchJournalPanel) return;

            const self = this;
            const journalFetch = async (url, targetPf) => {
                const res = await fetch(url, {
                    credentials: 'same-origin',
                    headers: self.getAuthHeaders(targetPf),
                    cache: 'no-store'
                });
                if (res.status === 401) {
                    if (self.ownerAuthenticated) self.logout(true);
                    throw new Error(uiText("เซสชันหมดอายุ กรุณาเข้าสู่ระบบใหม่"));
                }
                return res;
            };
            const journalProvider = {
                async listRuns(params) {
                    const targetPf = params.portfolio || self.selectedMusePortfolio || 'main';
                    const query = new URLSearchParams();
                    query.set('portfolio', targetPf);
                    if (params.limit) query.set('limit', params.limit);
                    if (params.after_id) query.set('after_id', params.after_id);
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/runs?${query.toString()}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                },
                async listDecisions(params) {
                    const targetPf = params.portfolio || self.selectedMusePortfolio || 'main';
                    const query = new URLSearchParams();
                    query.set('portfolio', targetPf);
                    if (params.run_id) query.set('run_id', params.run_id);
                    if (params.limit) query.set('limit', params.limit);
                    if (params.after_id) query.set('after_id', params.after_id);
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/decisions?${query.toString()}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                },
                async getFreshness(params) {
                    const targetPf = (params && params.portfolio) || self.selectedMusePortfolio || 'main';
                    const query = new URLSearchParams();
                    query.set('portfolio', targetPf);
                    if (params && params.run_id) query.set('run_id', params.run_id);
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/freshness?${query.toString()}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                },
                async getDecisionOutcome(decisionId, params) {
                    const targetPf = (params && params.portfolio) || self.selectedMusePortfolio || 'main';
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/decisions/${encodeURIComponent(decisionId)}/outcome?portfolio=${encodeURIComponent(targetPf)}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                },
                async getCalendar(params) {
                    const targetPf = (params && params.portfolio) || self.selectedMusePortfolio || 'main';
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/calendar?portfolio=${encodeURIComponent(targetPf)}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                },
                async getRun(id, params) {
                    const portfolio = params.portfolio;
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/runs/${encodeURIComponent(id)}?portfolio=${encodeURIComponent(portfolio)}`, portfolio);
                    if (!res.ok) throw new Error('ไม่พบ run หรือไม่มีสิทธิ์ในพอร์ตนี้');
                    return res.json();
                },
                async getDecision(id, params) {
                    const portfolio = params.portfolio;
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/decisions/${encodeURIComponent(id)}?portfolio=${encodeURIComponent(portfolio)}`, portfolio);
                    if (!res.ok) throw new Error('ไม่พบ decision หรือไม่มีสิทธิ์ในพอร์ตนี้');
                    return res.json();
                },
                async getDailyBriefing(params) {
                    const targetPf = (params && params.portfolio) || self.selectedMusePortfolio || 'main';
                    const query = new URLSearchParams();
                    query.set('portfolio', targetPf);
                    if (params && params.date) query.set('date', params.date);
                    const res = await journalFetch(`${self.getApiBase()}/api/muse/journal/briefing?${query.toString()}`, targetPf);
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    return res.json();
                }
            };

            this.researchJournalPanel = new ResearchJournalPanel(container, {
                provider: journalProvider,
                dataSource: 'api',
                mode: this.museReadState.status.phase === 'ready' ? this.museConfig.mode : null,
                onNavigateOrder: reference => this.openJournalOrder(reference),
                portfolio: this.selectedMusePortfolio || 'main'
            });
        },
        getPortfolioNewsHeaders(isMutation = false) {
            const headers = { "Content-Type": "application/json" };
            if (isMutation) {
                if (this.csrfToken) headers['X-CSRF-Token'] = this.csrfToken;
                if (this.actionToken) headers['X-Owner-Action-Token'] = this.actionToken;
            }
            return headers;
        },
        syncPortfolioNewsAuth() {
            this.portfolioNewsPanel?.setAuthContext({
                principalRole: this.ownerAuthenticated ? this.authRole : 'PUBLIC',
                hasActionSession: this.actionSessionActive,
                apiBaseForDocs: this.getApiBase(),
            });
        },
        initPortfolioNews() {
            if (this.isPlayground) return;
            if (typeof PortfolioNewsPanel === 'undefined') return;
            const container = typeof document !== 'undefined' ? document.getElementById('portfolio-news-container') : null;
            if (!container) return;
            if (this.portfolioNewsPanel) {
                this.portfolioNewsPanel.setAuthContext({
                    principalRole: this.authRole,
                    hasActionSession: this.actionSessionActive,
                    apiBaseForDocs: this.getApiBase(),
                });
                return;
            }

            const self = this;
            const newsProvider = {
                async getHoldings(params) {
                    const sessionId = self.ownerSessionId;
                    const headers = self.getPortfolioNewsHeaders(false);
                    const res = await fetch(`${self.getApiBase()}/api/portfolio-news/holdings`, {
                        credentials: 'same-origin',
                        headers,
                        ...(params && params.signal ? { signal: params.signal } : {}),
                    });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        if (res.status === 401 && self.ownerAuthenticated && sessionId === self.ownerSessionId) self.logout(true);
                        const e = new Error(err.detail || `HTTP ${res.status}`);
                        e.httpStatus = res.status;
                        throw e;
                    }
                    return res.json();
                },
                async getDigest(params) {
                    const sessionId = self.ownerSessionId;
                    const query = new URLSearchParams();
                    if (params && params.date) query.set('date', params.date);
                    if (Number.isInteger(params?.revision) && params.revision > 0) query.set('revision', params.revision);
                    const headers = self.getPortfolioNewsHeaders(false);
                    const qs = query.toString();
                    const res = await fetch(`${self.getApiBase()}/api/portfolio-news/digests${qs ? '?' + qs : ''}`, {
                        credentials: 'same-origin',
                        headers,
                        ...(params && params.signal ? { signal: params.signal } : {}),
                    });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        if (res.status === 401 && self.ownerAuthenticated && sessionId === self.ownerSessionId) self.logout(true);
                        const e = new Error(err.detail || `HTTP ${res.status}`);
                        e.httpStatus = res.status;
                        throw e;
                    }
                    return res.json();
                },
                async listTokens(params) {
                    const sessionId = self.ownerSessionId;
                    const headers = self.getPortfolioNewsHeaders(false);
                    const res = await fetch(`${self.getApiBase()}/api/portfolio-news/access-tokens`, {
                        credentials: 'same-origin',
                        headers,
                        ...(params && params.signal ? { signal: params.signal } : {}),
                    });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        if (res.status === 401 && self.ownerAuthenticated && sessionId === self.ownerSessionId) self.logout(true);
                        const e = new Error(err.detail || `HTTP ${res.status}`);
                        e.httpStatus = res.status;
                        throw e;
                    }
                    return res.json();
                },
                async issueToken(body) {
                    const sessionId = self.ownerSessionId;
                    const headers = self.getPortfolioNewsHeaders(true);
                    const res = await fetch(`${self.getApiBase()}/api/portfolio-news/access-tokens`, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers,
                        body: JSON.stringify(body),
                    });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        if (res.status === 401 && self.ownerAuthenticated && sessionId === self.ownerSessionId) self.handleMutation401(err.detail);
                        const e = new Error(err.detail || `HTTP ${res.status}`);
                        e.httpStatus = res.status;
                        throw e;
                    }
                    return res.json();
                },
                async revokeToken(tokenId) {
                    const sessionId = self.ownerSessionId;
                    const headers = self.getPortfolioNewsHeaders(true);
                    const res = await fetch(`${self.getApiBase()}/api/portfolio-news/access-tokens/${encodeURIComponent(tokenId)}`, {
                        method: 'DELETE',
                        credentials: 'same-origin',
                        headers,
                    });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        if (res.status === 401 && self.ownerAuthenticated && sessionId === self.ownerSessionId) self.handleMutation401(err.detail);
                        const e = new Error(err.detail || `HTTP ${res.status}`);
                        e.httpStatus = res.status;
                        throw e;
                    }
                    return res.json();
                },
            };

            this.portfolioNewsPanel = new PortfolioNewsPanel(container, {
                provider: newsProvider,
                dataSource: 'api',
                principalRole: this.authRole,
                hasActionSession: this.actionSessionActive,
                apiBaseForDocs: this.getApiBase(),
                onRequireLogin: () => this.redirectToOwnerLogin(),
                onRequireActionSession: () => this.requireActionSession(),
            });
        },
        openNewsTab() {
            if (this.isPlayground) { this.openJournalTab(); return; }
            if (!this.ownerAuthenticated || this.authRole === 'PUBLIC') { this.redirectToOwnerLogin(); return; }
            this.currentTab = 'journal';
            this.journalSubView = 'news';
            this.initPortfolioNews();
            if (this.portfolioNewsPanel) {
                this.portfolioNewsPanel.setAuthContext({
                    principalRole: this.authRole,
                    hasActionSession: this.actionSessionActive,
                    apiBaseForDocs: this.getApiBase(),
                });
                if (this.authRole === 'HUMAN') {
                    this.portfolioNewsPanel.refresh();
                }
            }
        },
        openAgentJournalSubView() {
            this.openJournalTab();
        },
        openJournalTab() {
            if (!this.ownerAuthenticated || this.authRole === 'PUBLIC') { this.redirectToOwnerLogin(); return; }
            this.currentTab = 'journal';
            this.journalSubView = 'agent_journal';
            this.initResearchJournal();
            if (!this.researchJournalPanel) { this.workspaceNotice = "เปิด Journal ไม่สำเร็จ กรุณาโหลดหน้าใหม่"; return; }
            if (this.researchJournalPanel.portfolio !== this.selectedMusePortfolio) this.researchJournalPanel.setPortfolio(this.selectedMusePortfolio);
            this.researchJournalPanel.showView('journal');
            this.$nextTick(() => this.researchJournalPanel.focusCurrentView());
        },
        selectJournalPortfolio(pf) {
            return this.selectMusePortfolio(pf);
        }
    }
};
