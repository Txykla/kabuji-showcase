let museEquityChartInstance = null;

const dashboardAi = {
    data(workspaceMode) {
        const initialPortfolio = workspaceMode === 'playground' ? 'playground' : 'main';
        const choices = [
            { name: 'main', label: 'Muse Main' },
            { name: 'playground', label: 'Playground (ทดลอง)' }
        ];
        return {
            workspaceDrawerOpen: false,
            workspaceBodyOverflow: null,
            initialPortfolio,
            selectedMusePortfolio: initialPortfolio,
            museContextEpoch: 0,
            museLoadSerial: 0,
            museListSerial: 0,
            museReadSerials: {},
            museReadState: Object.fromEntries(['status', 'portfolio', 'orders', 'alerts', 'triggered', 'equity'].map(key => [key, { phase: 'idle', portfolio: initialPortfolio, receivedAt: null, error: null }])),
            workspaceNotice: '',
            focusedOrderId: null,
            journalReturnContext: null,
            publicStatusSerial: 0,
            publicStatusPhase: 'idle',
            musePortfoliosList: workspaceMode === 'combined' ? choices : choices.filter(item => item.name === initialPortfolio),
            showNewPortfolioModal: false,
            creatingPortfolio: false,
            isLoadingMuse: false,
            newPortfolioForm: {
                name: '',
                initial_cash_usd: 10000,
                max_positions: 10,
                max_order_usd: 500,
                max_drawdown_pct: 0.0
            },
            publicAiStatus: null,
            savingMuseConfig: false,
            museConfig: {
                mode: 'paper',
                trading_halted: false,
                live_allocated_cash_usd: 0.0,
                paper_cash_usd: 10000.0,
                max_positions: 10,
                max_position_pct_nav: 12.0,
                max_order_usd: 500.0,
                max_daily_turnover_usd: 2000.0,
                max_drawdown_pct: 15.0
            },
            tempConfig: {
                live_allocated_cash_usd: 0.0,
                paper_cash_usd: 10000.0,
                max_positions: 10,
                max_position_pct_nav: 12.0,
                max_order_usd: 500.0,
                max_daily_turnover_usd: 2000.0,
                max_drawdown_pct: 15.0
            },
            museEquityData: {
                high_water_mark_usd: 10000.0,
                current_nav_usd: 10000.0,
                current_drawdown_pct: 0.0,
                max_drawdown_limit_pct: 15.0,
                equity_curve: []
            },
            equityDaysFilter: 30,
            museStatus: {
                webull_connected: null,
                webull_token_expires_at: null,
                market_session: null,
                market_info: {}
            },
            musePortfolio: {
                cash: 0.0,
                total_market_value: 0.0,
                nav: 0.0,
                positions: []
            },
            museOrders: [],
            museOrdersFilter: 'ALL',
            isReconciling: false,
            museAlerts: [],
            museTriggeredAlerts: [],
            newAlert: {
                symbol: '',
                condition: '>=',
                price: null,
                note: ''
            }
        };
    },
    computed: {
        museContextHasData() {
            return ['status', 'portfolio'].every(key => this.museReadState[key].portfolio === this.selectedMusePortfolio && this.museReadState[key].receivedAt) && this.museConfig.mode === this.musePortfolio.mode;
        },
        museContextReady() {
            return this.museContextHasData && ['status', 'portfolio'].every(key => this.museReadState[key].phase === 'ready');
        },
        activePortfolioNav() {
            const state = this.museReadState.portfolio;
            if (state.portfolio !== this.selectedMusePortfolio || !state.receivedAt) return null;
            const value = this.musePortfolio.nav;
            return value !== null && value !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
        },
        museModeLabel() {
            const state = this.museReadState.status;
            return state.portfolio === this.selectedMusePortfolio && state.receivedAt && ['paper', 'live'].includes(this.museConfig.mode) ? uiText(this.museConfig.mode.toUpperCase()) : uiText("ยังไม่ทราบโหมด");
        },
        brokerConnectionLabel() {
            const state = this.museReadState.status;
            if (!state.receivedAt || state.portfolio !== this.selectedMusePortfolio) return uiText("ยังไม่ทราบ");
            if (state.phase !== 'ready') return uiText("สถานะเก่า / ยังไม่ยืนยัน");
            if (this.museStatus.webull_connected === true) return uiText("มีสถานะ token (ยังไม่ยืนยันบัญชี)");
            if (this.museStatus.webull_connected === false) return uiText("ไม่มีสถานะ token ที่พร้อมใช้");
            return uiText("ยังไม่ทราบ");
        },
        workspaceMessage() {
            if (this.authRole === 'PUBLIC') return uiText("เข้าสู่ระบบของแอปเพื่อดูพอร์ตภายใน");
            const values = Object.values(this.museReadState);
            if (values.some(x => x.phase === 'error' || x.phase === 'stale')) return uiText("บางส่วนโหลดไม่สำเร็จ — ค่าที่มีเวลาเดิมเป็นข้อมูลล่าสุดที่เคยรับ ไม่ใช่ผลโหลดใหม่");
            if (values.some(x => x.phase === 'loading')) return uiText("กำลังโหลดข้อมูลของพอร์ตที่เลือก…");
            return this.museContextReady ? uiText("ข้อมูลพอร์ตพร้อมดู · ไม่ใช่การยืนยันบัญชี Webull") : uiText("ยังไม่มีข้อมูลพอร์ตปัจจุบัน");
        },
        workspaceErrors() {
            const labels = { status: uiText("สถานะพอร์ต"), portfolio: uiText("ยอดและตำแหน่ง"), orders: uiText("คำสั่ง"), alerts: uiText("เงื่อนไขแจ้งเตือน"), triggered: uiText("เหตุการณ์แจ้งเตือน"), equity: uiText("ประวัติ NAV") };
            return Object.entries(this.museReadState).filter(([, value]) => value.error).map(([key, value]) => ({ key, message: labels[key] + ': ' + value.error }));
        },
        filteredMuseOrders() {
            if (!this.museOrders) return [];
            if (this.museOrdersFilter === 'ALL') return this.museOrders;
            return this.museOrders.filter(o => o.status === this.museOrdersFilter);
        },
        museTotalPnl() {
            if (!this.musePortfolio || !this.musePortfolio.positions) return 0;
            return this.musePortfolio.positions.reduce((sum, p) => sum + (Number(p.unrealized_pnl) || 0), 0);
        },
        museServerTimeBkk() {
            if (this.museStatus && this.museStatus.market_info && this.museStatus.market_info.time_bkk) {
                return this.museStatus.market_info.time_bkk;
            }
            return new Date().toLocaleTimeString('th-TH', { hour12: false });
        }
    },
    methods: {
        currentInternalPortfolio(value) {
            return typeof value === 'string' ? value : (this.selectedMusePortfolio || 'main');
        },
        resetMuseView() {
            this.museContextEpoch++;
            this.museReadSerials = {};
            this.museReadState = Object.fromEntries(['status', 'portfolio', 'orders', 'alerts', 'triggered', 'equity'].map(key => [key, { phase: 'idle', portfolio: this.selectedMusePortfolio, receivedAt: null, error: null }]));
            this.musePortfolio = { cash: null, nav: null, total_market_value: null, mode: null, positions: [] };
            this.museStatus = { webull_connected: null, webull_token_expires_at: null, market_session: null, market_info: {} };
            this.museConfig = Object.fromEntries(Object.keys(this.museConfig).map(key => [key, null]));
            this.tempConfig = Object.fromEntries(Object.keys(this.tempConfig).map(key => [key, null]));
            this.museEquityData = { equity_curve: [] };
            this.museOrders = [];
            this.museAlerts = [];
            this.museTriggeredAlerts = [];
            this.focusedOrderId = null;
            this.workspaceNotice = '';
            this.journalReturnContext = null;
            if (museEquityChartInstance) { museEquityChartInstance.destroy(); museEquityChartInstance = null; }
        },
        async readMuseResource(key, pf, route, commit) {
            const portfolio = this.currentInternalPortfolio(pf);
            if (portfolio !== this.selectedMusePortfolio) return false;
            const epoch = this.museContextEpoch;
            const principal = this.ownerSessionId || this.authRole;
            const role = this.authRole;
            const authed = this.ownerAuthenticated;
            const serial = (this.museReadSerials[key] || 0) + 1;
            this.museReadSerials[key] = serial;
            const before = this.museReadState[key];
            this.museReadState[key] = { ...before, phase: 'loading', error: null, portfolio };
            const current = () => epoch === this.museContextEpoch && portfolio === this.selectedMusePortfolio && principal === (this.ownerSessionId || this.authRole) && role === this.authRole && authed === this.ownerAuthenticated && serial === this.museReadSerials[key];
            const controller = typeof AbortController === 'function' ? new AbortController() : null;
            const timeout = controller && typeof setTimeout === 'function' ? setTimeout(() => controller.abort(), 15000) : null;
            try {
                const res = await fetch(this.getApiBase() + route, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(portfolio),
                    cache: 'no-store',
                    ...(controller ? { signal: controller.signal } : {})
                });
                if (!current()) return false;
                if (res.status === 401 && this.ownerAuthenticated) {
                    this.logout(true);
                    return false;
                }
                if (!res.ok) { const error = new Error('HTTP'); error.httpStatus = res.status; throw error; }
                const data = await res.json();
                if (!current()) return false;
                if (!data || typeof data !== 'object' || (data.portfolio && data.portfolio !== portfolio)) throw new Error('Unexpected portfolio');
                commit(data);
                this.museReadState[key] = { phase: 'ready', portfolio, receivedAt: new Date().toISOString(), error: null };
                return true;
            } catch (error) {
                if (!current()) return false;
                const code = error.httpStatus;
                const message = code === 401 ? uiText("เซสชันหมดอายุ กรุณาเข้าสู่ระบบใหม่") : code === 403 ? uiText("ไม่มีสิทธิ์ดูข้อมูลพอร์ตนี้") : code === 404 ? uiText("ไม่พบข้อมูลพอร์ตนี้") : code ? uiText("โหลดไม่สำเร็จ (HTTP") + " " + code + uiText(") ลองใหม่อีกครั้ง") : uiText("อ่านข้อมูลไม่สำเร็จ ลองรีเฟรชอีกครั้ง");
                this.museReadState[key] = { ...before, portfolio, phase: before.receivedAt ? 'stale' : 'error', error: message };
                return false;
            } finally {
                if (timeout !== null) clearTimeout(timeout);
            }
        },
        openWorkspaceDrawer() {
            if (this.isMenuOpen) this.closeNavMenu({ restoreFocus: false });
            this.workspaceBodyOverflow = document.body.style.overflow;
            this.workspaceDrawerOpen = true;
            document.body.style.overflow = 'hidden';
            this.$nextTick(() => this.$refs.workspaceDrawer?.querySelector('button')?.focus());
        },
        closeWorkspaceDrawer() {
            this.workspaceDrawerOpen = false;
            document.body.style.overflow = this.workspaceBodyOverflow ?? '';
            this.workspaceBodyOverflow = null;
            this.$nextTick(() => this.$refs.drawerOpener?.focus());
        },
        trapDrawerFocus(event) {
            const items = [...this.$refs.workspaceDrawer.querySelectorAll('button:not(:disabled), a[href]')];
            const first = items[0], last = items[items.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
        },
        async selectMusePortfolio(pf) {
            if (typeof pf !== 'string' || !/^[a-zA-Z0-9_-]{2,50}$/.test(pf)) return;
            if (this.workspaceMode === 'account' && pf !== 'main') return;
            if (this.isPlayground && ['main', 'all'].includes(pf.toLowerCase())) return;
            this.selectedMusePortfolio = pf;
            this.resetMuseView();
            if (this.researchJournalPanel) this.researchJournalPanel.setPortfolio(pf);
            return this.loadMuseData();
        },
        async fetchPublicAiStatus(isBackground = false) {
            if (isBackground && typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
            const serial = ++this.publicStatusSerial;
            const sessionId = this.ownerSessionId;
            if (!isBackground) this.publicStatusPhase = 'loading';
            try {
                const fetchOpts = isBackground ? { credentials: 'same-origin', priority: 'low' } : { credentials: 'same-origin' };
                const res = await fetch('/api/v1/visitor/ai-status', fetchOpts);
                if (res.status === 401) {
                    if (this.ownerAuthenticated && sessionId === this.ownerSessionId) this.logout(true);
                    throw new Error('Unauthorized');
                }
                if (!res.ok) throw new Error('Unavailable market status');
                const data = await res.json();
                if (serial !== this.publicStatusSerial || (sessionId && !this.ownerAuthenticated)) return;
                this.publicAiStatus = data;
                this.publicStatusPhase = 'ready';
            } catch (_) {
                if (serial === this.publicStatusSerial) this.publicStatusPhase = this.publicAiStatus ? 'stale' : 'error';
            }
        },
        async loadMuseData() {
            const serial = ++this.museLoadSerial;
            const epoch = this.museContextEpoch;
            const pf = this.selectedMusePortfolio || 'main';
            this.isLoadingMuse = true;
            try {
                if (epoch !== this.museContextEpoch || pf !== this.selectedMusePortfolio || serial !== this.museLoadSerial) return;
                const tasks = [this.loadMusePortfoliosList(), this.loadMuseStatus(pf), this.loadMusePortfolio(pf), this.loadMuseOrders(pf), this.loadMuseAlerts(pf), this.loadMuseTriggeredAlerts(pf), this.loadMuseEquityCurve(this.equityDaysFilter || 30, pf)];
                if (this.authRole === 'HUMAN' && !this.isPlayground) {
                    tasks.push(this.loadCapitalLedger());
                    if (this.actionSessionActive) tasks.push(this.loadVaultStatus());
                }
                await Promise.allSettled(tasks);
            } finally {
                if (serial === this.museLoadSerial) this.isLoadingMuse = false;
            }
        },
        async loadMuseStatus(pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            return this.readMuseResource('status', targetPf, '/api/muse/status?portfolio=' + encodeURIComponent(targetPf), data => {
                if (!['paper', 'live'].includes(data.mode) || typeof data.trading_halted !== 'boolean' || !data.limits) throw new Error('Incomplete status');
                const limits = data.limits;
                for (const key of ['max_positions', 'max_position_pct_nav', 'max_order_usd', 'max_daily_turnover_usd']) {
                    if (limits[key] === null || limits[key] === undefined || !Number.isFinite(Number(limits[key]))) throw new Error('Incomplete limits');
                }
                const number = value => value !== null && value !== undefined && Number.isFinite(Number(value)) ? Number(value) : null;
                this.museStatus = data;
                const preserveEdits = Object.keys(this.tempConfig).some(key => this.tempConfig[key] !== this.museConfig[key]);
                this.museConfig = { mode: data.mode, trading_halted: data.trading_halted, live_allocated_cash_usd: number(data.live_allocated_cash_usd ?? limits.live_allocated_cash_usd), paper_cash_usd: number(data.paper_cash_usd ?? limits.paper_cash_usd), max_positions: number(limits.max_positions), max_position_pct_nav: number(limits.max_position_pct_nav), max_order_usd: number(limits.max_order_usd), max_daily_turnover_usd: number(limits.max_daily_turnover_usd), max_drawdown_pct: number(limits.max_drawdown_pct) };
                if (!preserveEdits) this.tempConfig = Object.fromEntries(['live_allocated_cash_usd', 'paper_cash_usd', 'max_positions', 'max_position_pct_nav', 'max_order_usd', 'max_daily_turnover_usd', 'max_drawdown_pct'].map(key => [key, this.museConfig[key]]));
                if (this.researchJournalPanel) this.researchJournalPanel.setMode(data.mode);
            });
        },
        async loadMusePortfolio(pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            return this.readMuseResource('portfolio', targetPf, '/api/muse/portfolio?portfolio=' + encodeURIComponent(targetPf), data => {
                if (data.status !== 'success' || data.nav === null || data.nav === undefined || !Number.isFinite(Number(data.nav))) throw new Error('Invalid portfolio');
                this.musePortfolio = data;
            });
        },
        async loadMuseEquityCurve(days = 30, pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            this.equityDaysFilter = days;
            const result = await this.readMuseResource('equity', targetPf, '/api/muse/equity-curve?days=' + encodeURIComponent(days) + '&portfolio=' + encodeURIComponent(targetPf), data => {
                if (data.status !== 'success' || !Array.isArray(data.equity_curve)) throw new Error('Invalid equity history');
                this.museEquityData = data;
            });
            if (result) this.$nextTick(() => this.renderMuseEquityChart());
            return result;
        },
        renderMuseEquityChart() {
            if (typeof Chart === 'undefined') return;
            const canvas = document.getElementById('museEquityCanvas');
            if (!canvas) return;
            const ctx = canvas.getContext('2d');
            if (museEquityChartInstance) {
                museEquityChartInstance.destroy();
            }
            const snapshots = this.museEquityData.equity_curve || [];
            if (snapshots.length === 0) return;
            const labels = snapshots.map(s => {
                const d = new Date(s.timestamp);
                return d.toLocaleDateString(this.displayLocale || 'th-TH', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
            });
            const navs = snapshots.map(s => this.currencyValue(s.nav, 'USD'));
            const hwms = snapshots.map(s => this.currencyValue(s.high_water_mark, 'USD'));
            const drawdowns = snapshots.map(s => -Math.abs(s.drawdown_pct));

            museEquityChartInstance = new Chart(ctx, {
                type: 'line',
                data: {
                    labels: labels,
                    datasets: [
                        {
                            label: uiText("Portfolio NAV ({0})", this.currencyMode),
                            data: navs,
                            borderColor: '#0284c7', // Sky-600
                            backgroundColor: 'rgba(2, 132, 199, 0.1)',
                            borderWidth: 2,
                            fill: true,
                            tension: 0.2,
                            yAxisID: 'y'
                        },
                        {
                            label: uiText("High-Water Mark ({0})", this.currencyMode),
                            data: hwms,
                            borderColor: '#10b981', // Emerald-500
                            borderDash: [5, 5],
                            borderWidth: 1.5,
                            fill: false,
                            pointRadius: 0,
                            tension: 0,
                            yAxisID: 'y'
                        },
                        {
                            label: uiText("Drawdown (%)"),
                            data: drawdowns,
                            borderColor: '#f43f5e', // Rose-500
                            backgroundColor: 'rgba(244, 63, 94, 0.15)',
                            borderWidth: 1.5,
                            fill: true,
                            pointRadius: 0,
                            tension: 0.2,
                            yAxisID: 'y1'
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    interaction: {
                        mode: 'index',
                        intersect: false,
                    },
                    scales: {
                        x: {
                            grid: { color: this.chartPalette().grid },
                            ticks: { color: this.chartPalette().text, font: { size: 10, family: 'monospace' }, maxTicksLimit: 8 }
                        },
                        y: {
                            type: 'linear',
                            display: true,
                            position: 'left',
                            grid: { color: this.chartPalette().grid },
                            ticks: {
                                color: '#38bdf8',
                                font: { size: 10, family: 'monospace' },
                                callback: val => this.money(val, this.currencyMode)
                            }
                        },
                        y1: {
                            type: 'linear',
                            display: true,
                            position: 'right',
                            grid: { drawOnChartArea: false },
                            ticks: {
                                color: '#f43f5e',
                                font: { size: 10, family: 'monospace' },
                                callback: val => val + '%'
                            }
                        }
                    },
                    plugins: {
                        legend: {
                            labels: { color: this.chartPalette().text, font: { size: 11, family: 'sans-serif' } }
                        },
                        tooltip: {
                            callbacks: {
                                label: ctx => {
                                    if (ctx.parsed.y === null) return uiText("ไม่มีข้อมูล FX");
                                    if (ctx.datasetIndex === 2) {
                                        return ` Drawdown: ${ctx.parsed.y.toFixed(2)}%`;
                                    }
                                    return ` ${ctx.dataset.label}: ${this.money(ctx.parsed.y, this.currencyMode)}`;
                                }
                            }
                        }
                    }
                }
            });
        },
        async loadMusePortfoliosList() {
            if (!this.ownerAuthenticated || this.authRole === 'PUBLIC' || this.workspaceMode === 'account') return;
            const serial = ++this.museListSerial;
            const principal = this.ownerSessionId;
            const role = this.authRole;
            const controller = typeof AbortController === 'function' ? new AbortController() : null;
            const timeout = controller && typeof setTimeout === 'function' ? setTimeout(() => controller.abort(), 15000) : null;
            try {
                const res = await fetch(this.getApiBase() + '/api/muse/portfolios', {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store',
                    ...(controller ? { signal: controller.signal } : {})
                });
                if (serial !== this.museListSerial || principal !== this.ownerSessionId || role !== this.authRole || !this.ownerAuthenticated || this.authRole === 'PUBLIC') return;
                if (res.status === 401) { this.logout(true); return; }
                if (!res.ok) return;
                const data = await res.json();
                if (serial !== this.museListSerial || principal !== this.ownerSessionId || role !== this.authRole || !this.ownerAuthenticated || this.authRole === 'PUBLIC') return;
                if (Array.isArray(data?.portfolios)) {
                    this.musePortfoliosList = this.isPlayground
                        ? data.portfolios.filter(portfolio => portfolio.name !== 'main' && portfolio.mode === 'paper')
                        : data.portfolios;
                }
            } catch (_) { /* The active portfolio can still load even when discovery is unavailable. */ }
            finally { if (timeout !== null) clearTimeout(timeout); }
        },
        openNewPortfolioModal() {
            this.newPortfolioForm = {
                name: '',
                initial_cash_usd: 10000,
                max_positions: 10,
                max_order_usd: 500,
                max_drawdown_pct: 0.0
            };
            this.showNewPortfolioModal = true;
        },
        async submitCreatePortfolio() {
            if (!this.requireActionSession()) return;
            this.creatingPortfolio = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/portfolios`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify(this.newPortfolioForm)
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    this.showNewPortfolioModal = false;
                    const createdName = this.newPortfolioForm.name.toLowerCase().trim();
                    await this.loadMusePortfoliosList();
                    await this.selectMusePortfolio(createdName);
                    alert(uiText("สร้าง Sub-Portfolio '{0}' สำเร็จแล้ว!", createdName));
                } else {
                    alert(uiText("! ไม่สามารถสร้างพอร์ตได้:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            } finally {
                this.creatingPortfolio = false;
            }
        },
        async deleteCurrentSubPortfolio() {
            if (!this.requireActionSession()) return;
            const pf = this.selectedMusePortfolio;
            if (pf === 'main' || pf === 'playground') return;
            if (!confirm(uiText("ยืนยันการลบ Sub-Portfolio '{0}' หรือไม่?\n\nข้อมูล Order, Position, Alert และประวัติ NAV ทั้งหมดของพอร์ตนี้จะถูกลบถาวร!", pf))) {
                return;
            }
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/portfolios/${encodeURIComponent(pf)}`, {
                    method: 'DELETE',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(pf)
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    await this.selectMusePortfolio('main');
                    await this.loadMusePortfoliosList();
                    alert(uiText("ลบ Sub-Portfolio '{0}' เรียบร้อยแล้ว", pf));
                } else {
                    alert(uiText("! ลบพอร์ตไม่สำเร็จ:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        async resetCurrentSubPortfolio() {
            if (!this.requireActionSession()) return;
            const pf = this.selectedMusePortfolio;
            if (pf === 'main') return;
            if (!confirm(uiText("ยืนยันรีเซ็ต Sub-Portfolio '{0}' กลับสู่เงินสดเริ่มต้น $10,000 และเคลียร์ Position ทั้งหมดหรือไม่?", pf))) {
                return;
            }
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/portfolios/${encodeURIComponent(pf)}/reset`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(pf)
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    await this.loadMuseData();
                    await this.loadMusePortfoliosList();
                    alert(uiText("รีเซ็ตพอร์ต '{0}' เรียบร้อยแล้ว", pf));
                } else {
                    alert(uiText("! รีเซ็ตไม่สำเร็จ:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        async loadMuseOrders(pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            return this.readMuseResource('orders', targetPf, '/api/muse/orders?portfolio=' + encodeURIComponent(targetPf), data => {
                if (!Array.isArray(data.orders)) throw new Error('Invalid list');
                this.museOrders = data.orders;
            });
        },
        async reconcileLiveOrders() {
            if (!this.requireActionSession()) return;
            this.isReconciling = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/orders/reconcile`, {
                    method: "POST",
                    credentials: 'same-origin',
                    headers: this.getActionHeaders('main')
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok) {
                    const count = data.count || 0;
                    if (count > 0) {
                        alert(uiText("Reconciled {0} live orders from Webull OpenAPI", count));
                    } else {
                        alert(uiText("All live orders are up-to-date with Webull"));
                    }
                } else {
                    alert("Reconciliation error: " + (data.detail || JSON.stringify(data)));
                }
                await Promise.all([this.loadMuseOrders('main'), this.loadAgentLiveOrders()]);
                await this.loadMusePortfolio('main');
            } catch (err) {
                alert("Reconciliation request failed: " + err.message);
            } finally {
                this.isReconciling = false;
            }
        },
        async loadMuseAlerts(pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            return this.readMuseResource('alerts', targetPf, '/api/muse/alerts?portfolio=' + encodeURIComponent(targetPf), data => {
                if (!Array.isArray(data.alerts)) throw new Error('Invalid list');
                this.museAlerts = data.alerts;
            });
        },
        async loadMuseTriggeredAlerts(pf = null) {
            const targetPf = this.currentInternalPortfolio(pf);
            return this.readMuseResource('triggered', targetPf, '/api/muse/alerts/triggered?portfolio=' + encodeURIComponent(targetPf), data => {
                if (!Array.isArray(data.triggered_events)) throw new Error('Invalid list');
                this.museTriggeredAlerts = data.triggered_events;
            });
        },
        async toggleKillSwitch() {
            if (!this.requireActionSession()) return;
            const pf = this.selectedMusePortfolio || 'main';
            const willHalt = !this.museConfig.trading_halted;
            const promptMsg = willHalt
                ? uiText("ยืนยันกดฉุกเฉิน KILL SWITCH สำหรับพอร์ต {0} หรือไม่? ระบบจะระงับคำสั่งซื้อขายทั้งหมดทันที!", pf.toUpperCase())
                : uiText("ยืนยันการปลดล็อกระบบเทรด สำหรับพอร์ต {0} เพื่อให้กลับมารับคำสั่งอีกครั้ง?", pf.toUpperCase());
            if (!confirm(promptMsg)) return;

            this.savingMuseConfig = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/config?portfolio=${encodeURIComponent(pf)}`, {
                    method: 'PUT',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(pf),
                    body: JSON.stringify({ trading_halted: willHalt })
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    this.museConfig.trading_halted = willHalt;
                    await this.loadMusePortfoliosList();
                    alert(willHalt ? uiText("สั่งหยุดการเทรดฉุกเฉินเรียบร้อยแล้ว") : uiText("ปลดล็อกการเทรดเรียบร้อยแล้ว"));
                } else {
                    alert(uiText("! ไม่สามารถเปลี่ยนสถานะได้:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            } finally {
                this.savingMuseConfig = false;
            }
        },
        async setMuseMode(mode) {
            if (!this.requireActionSession()) return;
            if (this.selectedMusePortfolio !== 'main') {
                alert(uiText("Sub-portfolios รองรับเฉพาะโหมด Paper เท่านั้น ไม่สามารถสลับเป็น LIVE ได้"));
                return;
            }
            if (mode === 'live' && Number(this.museConfig.live_allocated_cash_usd || 0) <= 0) {
                if (!confirm(uiText("สลับเป็นโหมด LIVE: ปัจจุบันงบเงินจริงตั้งไว้ที่ $0.00 USD คุณต้องการสลับโหมดก่อน แล้วค่อยกรอกงบเงินจริงภายหลังใช่หรือไม่?"))) {
                    return;
                }
            }
            this.savingMuseConfig = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/config?portfolio=main`, {
                    method: 'PUT',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders('main'),
                    body: JSON.stringify({ mode: mode })
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    this.museConfig.mode = mode;
                    await this.loadMuseStatus('main');
                    await this.loadMusePortfolio('main');
                    await this.loadMusePortfoliosList();
                    alert(uiText("สลับโหมดเป็น {0} เรียบร้อยแล้ว", mode.toUpperCase()));
                } else {
                    alert(uiText("! ไม่สามารถเปลี่ยนโหมดได้:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            } finally {
                this.savingMuseConfig = false;
            }
        },
        async saveRiskConfig() {
            if (!this.requireActionSession()) return;
            this.savingMuseConfig = true;
            const pf = this.selectedMusePortfolio || 'main';
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/config?portfolio=${encodeURIComponent(pf)}`, {
                    method: 'PUT',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(pf),
                    body: JSON.stringify(this.tempConfig)
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    alert(uiText("บันทึกงบประมาณและเกณฑ์ความเสี่ยงเรียบร้อยแล้ว!"));
                    await this.loadMuseStatus(pf);
                    await this.loadMusePortfolio(pf);
                    await this.loadMusePortfoliosList();
                } else {
                    alert(uiText("! การบันทึกล้มเหลว:") + " " + (data.detail || JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            } finally {
                this.savingMuseConfig = false;
            }
        },
        async reconnectWebullNow() {
            if (!this.requireActionSession()) return;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/reconnect-webull`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders()
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    alert(uiText("เชื่อมต่อ Webull สำเร็จ!\nสถานะ: {0}\nวันหมดอายุ: {1}", uiText(data.connected ? 'ปกติ' : 'ไม่ได้เชื่อมต่อ'), data.token_expires_at || '-'));
                    await this.loadMuseStatus();
                } else {
                    alert(uiText("! ไม่สามารถเชื่อมต่อ Webull:") + " " + JSON.stringify(data));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        async createQuickAlert() {
            if (!this.requireActionSession()) return;
            if (!this.newAlert.symbol || !this.newAlert.price) {
                alert(uiText("กรุณากรอก Symbol และราคาเป้าหมาย"));
                return;
            }
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/alerts`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify({
                        symbol: this.newAlert.symbol.trim().toUpperCase(),
                        condition: this.newAlert.condition,
                        price: Number(this.newAlert.price),
                        note: this.newAlert.note || '',
                        one_shot: true
                    })
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok && data.status === 'success') {
                    alert(uiText("ตั้ง Alert {0} {1} ${2} เรียบร้อยแล้ว", this.newAlert.symbol, this.newAlert.condition, this.newAlert.price));
                    this.newAlert.symbol = '';
                    this.newAlert.price = null;
                    this.newAlert.note = '';
                    await this.loadMuseAlerts();
                } else {
                    alert(uiText("! การตั้ง Alert ล้มเหลว:") + " " + JSON.stringify(data));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        async deleteMuseAlert(id) {
            if (!this.requireActionSession()) return;
            if (!confirm(uiText("ต้องการลบ Alert นี้หรือไม่?"))) return;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/alerts/${id}`, {
                    method: 'DELETE',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders()
                });
                if (res.status === 401) {
                    const data = await res.json().catch(() => ({}));
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok) {
                    await this.loadMuseAlerts();
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาด:") + " " + err.message);
            }
        },
        async ackTriggeredAlert(id) {
            if (!this.requireActionSession()) return;
            try {
                const res = await fetch(`${this.getApiBase()}/api/muse/alerts/${id}/ack`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders()
                });
                if (res.status === 401) {
                    const data = await res.json().catch(() => ({}));
                    this.handleMutation401(data?.detail);
                    return;
                }
                if (res.ok) {
                    await this.loadMuseTriggeredAlerts();
                }
            } catch (err) {
                console.warn("Ack alert failed:", err);
            }
        },
        formatBkkTime(isoStr) {
            if (!isoStr) return '-';
            const d = new Date(isoStr);
            return d.toLocaleString(this.displayLocale, {
                timeZone: 'Asia/Bangkok',
                year: 'numeric',
                month: '2-digit',
                day: '2-digit',
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit',
                hour12: false
            });
        },
        formatTokenExpiry(isoStr) {
            if (!isoStr) return '-';
            const d = new Date(isoStr);
            const diffDays = Math.round((d.getTime() - Date.now()) / (24 * 3600 * 1000));
            return `${d.toISOString().split('T')[0]} (${diffDays > 0 ? diffDays + " " + uiText("วันคงเหลือ") : uiText("หมดอายุแล้ว")})`;
        },
        formatPnlPct(pnl, cost) {
            if (!cost || cost <= 0) return '0.00';
            return ((Number(pnl || 0) / Number(cost)) * 100).toFixed(2);
        },
        getStatusBadgeClass(status) {
            const map = {
                'FILLED': 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
                'SUBMITTED': 'bg-sky-500/20 text-sky-300 border-sky-500/40',
                'REJECTED': 'bg-rose-500/20 text-rose-300 border-rose-500/40',
                'CANCELLED': 'bg-slate-700/40 text-slate-400 border-slate-600/40'
            };
            return map[status] || 'bg-slate-800 text-slate-300 border-slate-700';
        }
    }
};
