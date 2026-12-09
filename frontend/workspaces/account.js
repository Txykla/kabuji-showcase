let pieChartInstance = null;
let navChartInstance = null;

const dashboardAccount = {
    data() {
        return {
            analyticsActive: false,
            selectedAllocationTheme: null,
            allocationThemes: {},
            leadersMobileTab: 'stocks',
            currencyMode: window.KabujiPreferences.getDisplay('currency') || 'THB',
            isLeadersCollapsed: false, // Collapsible leaders (R2),
            syncing: false,
            summary: { total_market_value: 0, total_cash_balance: 0, total_unrealized_pnl: 0 },
            holdings: [],
            holdingsSearchQuery: '',
            sortMode: 'worst', // 'worst' (ขาดทุนมากสุด), 'best' (กำไรมากสุด), 'value', 'symbol', 'none' (ค่าเดิม),
            rawNavData: [],
            portfolioLoadSerial: 0,
            navLoadSerial: 0,
            leadersLoadSerial: 0,
            capitalLedger: null,
            capitalPhase: 'idle',
            capitalError: '',
            capitalSaveError: '',
            capitalNotice: '',
            capitalExpanded: false,
            capitalSaving: false,
            capitalLoadSerial: 0,
            capitalOperationSerial: 0,
            capitalOffset: 0,
            capitalDraftKey: '',
            capitalDraftSignature: '',
            capitalForm: { kind: 'deposit', currency: 'THB', amount: '', fx_rate: '', occurred_at: '', note: '' },
            capitalCsvFile: null,
            capitalCsvPreview: null,
            capitalCsvResult: null,
            capitalCsvErrors: [],
            capitalCsvBusy: false,
            capitalCsvSerial: 0,
            capitalDrive: null,
            capitalDriveLink: '',
            capitalDriveError: '',
            capitalDriveBusy: null,
            capitalDriveSerial: 0,
            navTimeframes: {},
            selectedTf: '30D',
            chartViewMode: 'val',
            activeStat: { start_val: null, latest_val: null, diff_amount: null, diff_pct: null },
            leadersTf: '1d', // '1d' (วันนี้), '1w' (สัปดาห์นี้), '1m' (1 เดือน), '3m' (3 เดือน), '1y' (1 ปี), 'all' (สะสม),
            leadersData: null,
            leadersLoadError: '',
            loadingLeaders: false
        };
    },
    computed: {
        secondaryCurrency() { return this.currencyMode === 'THB' ? 'USD' : 'THB'; },
        capitalMetrics() { return [
            { field: 'account_value', label: uiText("มูลค่าบัญชีรวม") },
            { field: 'net_contributions', label: uiText("เงินต้นสุทธิที่บันทึก") },
            { field: 'profit_amount', label: uiText("กำไรเทียบเงินต้น") },
        ]; },
        fxRate() {
            const rate = Number(this.summary.fx_rate ?? this.summary.exchange_rate?.usd_to_thb);
            return Number.isFinite(rate) && rate > 0 ? rate : null;
        },
        fxReference() {
            return this.fxRate ? uiText("1 USD = {0} THB · อ้างอิง snapshot", this.fxRate.toFixed(2)) : uiText("FX: ไม่มีอัตราอ้างอิงใน snapshot");
        },
        allocationLegend() {
            const colors = ['#38bdf8', '#818cf8', '#34d399', '#f59e0b', '#f43f5e', '#a78bfa', '#2dd4bf', '#fb7185', '#fbbf24', '#60a5fa'];
            const total = Object.values(this.allocationThemes).reduce((sum, value) => sum + Number(value), 0);
            return Object.entries(this.allocationThemes).map(([name, value], index) => ({ name, value, percent: total > 0 ? (value / total * 100).toFixed(1) : '0.0', color: colors[index % colors.length] }));
        },
        sortedHoldings() {
            if (!this.holdings || this.holdings.length === 0) return [];
            const list = [...this.holdings];
            if (this.sortMode === 'worst') {
                // เรียงจากขาดทุนมากสุดไปหากำไร (Ascending โดยใช้สกุล USD เป็นเกณฑ์เปรียบเทียบ)
                return list.sort((a, b) => {
                    const valA = a.unrealized_pnl_usd !== undefined ? a.unrealized_pnl_usd : a.unrealized_pnl;
                    const valB = b.unrealized_pnl_usd !== undefined ? b.unrealized_pnl_usd : b.unrealized_pnl;
                    return valA - valB;
                });
            } else if (this.sortMode === 'best') {
                // เรียงจากกำไรมากสุด/ขาดทุนน้อยสุดไปหาขาดทุน (Descending)
                return list.sort((a, b) => {
                    const valA = a.unrealized_pnl_usd !== undefined ? a.unrealized_pnl_usd : a.unrealized_pnl;
                    const valB = b.unrealized_pnl_usd !== undefined ? b.unrealized_pnl_usd : b.unrealized_pnl;
                    return valB - valA;
                });
            } else if (this.sortMode === 'value') {
                const value = holding => this.currencyValue(holding.market_value, holding.currency) ?? -Infinity;
                return list.sort((a, b) => value(b) - value(a));
            } else if (this.sortMode === 'symbol') {
                return list.sort((a, b) => String(a.symbol || '').localeCompare(String(b.symbol || '')));
            }
            return list;
        },
        displayedHoldings() {
            const base = this.sortedHoldings;
            const query = (this.holdingsSearchQuery || '').trim().toUpperCase();
            if (!query) return base;
            return base.filter(h =>
                String(h.symbol || '').toUpperCase().includes(query) ||
                String(h.theme || '').toUpperCase().includes(query)
            );
        },
        leadersTfLabel() {
            const map = {
                '1d': uiText("วันนี้ (1D)"),
                '1w': uiText("สัปดาห์นี้ (7 วัน)"),
                '1m': uiText("1 เดือน (30 วัน)"),
                '3m': uiText("3 เดือน (90 วัน)"),
                '1y': uiText("1 ปี (365 วัน)"),
                'all': uiText("พอร์ตสะสม (All-Time)")
            };
            if (!this.leadersData?.[this.leadersTf]?.stocks && this.leadersTf !== 'all') return uiText("สะสม · ยังไม่มีข้อมูลช่วงที่เลือก");
            return map[this.leadersTf] || this.leadersTf;
        },
        activeLeaders() {
            if (this.leadersData && this.leadersData[this.leadersTf]) {
                return this.leadersData[this.leadersTf];
            }
            return {
                top_stock_gainers: this.fallbackStockGainers,
                top_stock_losers: this.fallbackStockLosers,
                top_theme_gainers: this.fallbackThemeGainers,
                top_theme_losers: this.fallbackThemeLosers
            };
        },
        rankedLeaderItems() {
            // Filter the full response before ranking the visible leaders.
            return (kind, descending) => {
                const frame = this.leadersData?.[this.leadersTf];
                let items = kind === 'stocks' ? frame?.stocks : frame?.themes;
                if (!items && this.leadersTf === 'all') items = kind === 'stocks' ? this.holdings : this.themePerformanceList;
                if (!Array.isArray(items)) return [];
                const filtered = items.filter(item => item.pnl_percent !== null && item.pnl_percent !== undefined && Number.isFinite(Number(item.pnl_percent)) && (descending ? Number(item.pnl_percent) > 0 : Number(item.pnl_percent) < 0) && (!this.selectedAllocationTheme || item.theme === this.selectedAllocationTheme));
                return [...filtered].sort((a, b) => (Number(a.pnl_percent) - Number(b.pnl_percent)) * (descending ? -1 : 1)).slice(0, 3);
            };
        },
        topStockGainers() { return this.rankedLeaderItems('stocks', true); },
        topStockLosers() { return this.rankedLeaderItems('stocks', false); },
        topThemeGainers() { return this.rankedLeaderItems('themes', true); },
        topThemeLosers() { return this.rankedLeaderItems('themes', false); },
        leaderGroups() {
            return [
                { id: 'sg', kind: 'stocks', gain: true, title: uiText("Top Stock Gainers"), items: this.topStockGainers },
                { id: 'sl', kind: 'stocks', gain: false, title: uiText("Top Stock Losers"), items: this.topStockLosers },
                { id: 'tg', kind: 'themes', gain: true, title: uiText("Top Theme Gainers"), items: this.topThemeGainers },
                { id: 'tl', kind: 'themes', gain: false, title: uiText("Top Theme Losers"), items: this.topThemeLosers }
            ];
        },
        fallbackStockGainers() {
            if (!this.holdings || this.holdings.length === 0) return [];
            return [...this.holdings]
                .filter(h => h.pnl_percent !== null && h.pnl_percent !== undefined && Number.isFinite(Number(h.pnl_percent)) && Number(h.pnl_percent) > 0)
                .sort((a, b) => b.pnl_percent - a.pnl_percent)
                .slice(0, 3);
        },
        fallbackStockLosers() {
            if (!this.holdings || this.holdings.length === 0) return [];
            return [...this.holdings]
                .filter(h => h.pnl_percent !== null && h.pnl_percent !== undefined && Number.isFinite(Number(h.pnl_percent)) && Number(h.pnl_percent) < 0)
                .sort((a, b) => a.pnl_percent - b.pnl_percent)
                .slice(0, 3);
        },
        themePerformanceList() {
            if (!this.holdings || this.holdings.length === 0) return [];
            const map = {};
            for (const h of this.holdings) {
                const t = h.theme || 'General';
                if (!map[t]) {
                    map[t] = {
                        theme: t,
                        market_value_usd: 0,
                        unrealized_pnl_usd: 0,
                        stocks: []
                    };
                }
                map[t].market_value_usd += (h.market_value_usd || 0);
                map[t].unrealized_pnl_usd += (h.unrealized_pnl_usd || 0);
                map[t].stocks.push(h.symbol);
            }
            const list = Object.values(map).map(item => {
                const cost = item.market_value_usd - item.unrealized_pnl_usd;
                const pnl_pct = cost > 0 ? Number(((item.unrealized_pnl_usd / cost) * 100).toFixed(2)) : 0;
                return {
                    ...item,
                    cost_usd: cost,
                    pnl_percent: pnl_pct,
                    stock_count: item.stocks.length
                };
            });
            return list;
        },
        fallbackThemeGainers() {
            const list = [...this.themePerformanceList];
            return list.sort((a, b) => b.pnl_percent - a.pnl_percent).slice(0, 3);
        },
        fallbackThemeLosers() {
            const list = [...this.themePerformanceList];
            return list.sort((a, b) => a.pnl_percent - b.pnl_percent).slice(0, 3);
        }
    },
    methods: {
        async toggleCurrency() {
            this.currencyMode = this.currencyMode === 'THB' ? 'USD' : 'THB';
            window.KabujiPreferences.setDisplay('currency', this.currencyMode);
            this.updateActiveStat();
            await this.$nextTick();
            this.renderDynamicPieChart(this.allocationThemes);
            this.renderNavChart();
            this.renderMuseEquityChart();
        },
        currencyValue(value, source = 'USD', target = this.currencyMode) {
            if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) return null;
            const n = Number(value);
            if (source === target) return n;
            if (!this.fxRate || !['THB', 'USD'].includes(source)) return null;
            return target === 'THB' ? n * this.fxRate : n / this.fxRate;
        },
        money(value, source = 'USD', signed = false, target = this.currencyMode) {
            const n = this.currencyValue(value, source, target);
            if (n === null) return '— ' + target;
            return (signed && n >= 0 ? '+' : '') + (target === 'THB' ? '฿' : '$') + this.formatNum(n);
        },
        summaryMoney(field, secondary = false, signed = false) {
            const target = secondary ? (this.currencyMode === 'THB' ? 'USD' : 'THB') : this.currencyMode;
            const value = this.summary[target === 'USD' ? field + '_usd' : field];
            return this.money(value, target, signed, target);
        },
        async showOverview(analytics) {
            this.currentTab = 'overview';
            this.analyticsActive = analytics;
            await this.$nextTick();
            if (analytics) document.getElementById('portfolio-analytics')?.scrollIntoView({ behavior: 'smooth' });
            else window.scrollTo({ top: 0, behavior: 'smooth' });
            this.renderDynamicPieChart(this.allocationThemes);
            this.renderNavChart();
        },
        selectAllocationTheme(theme) {
            this.selectedAllocationTheme = theme === this.selectedAllocationTheme ? null : theme;
            this.isLeadersCollapsed = false;
            this.renderDynamicPieChart(this.allocationThemes);
        },
        sparklineValues(stock) {
            return (stock.sparkline_7d || []).map(point => Number(point.close)).filter(n => Number.isFinite(n) && n > 0);
        },
        sparklinePoints(stock) {
            const values = this.sparklineValues(stock);
            if (values.length < 2) return '';
            const min = Math.min(...values), span = Math.max(...values) - min;
            return values.map((v, i) => `${(2 + i * 72 / (values.length - 1)).toFixed(1)},${(span ? 26 - (v - min) * 24 / span : 14).toFixed(1)}`).join(' ');
        },
        sparklineRising(stock) {
            const values = this.sparklineValues(stock);
            return values.length > 1 && values[values.length - 1] >= values[0];
        },
        clearCapitalLedger() {
            this.capitalLoadSerial++;
            this.capitalOperationSerial++;
            this.capitalLedger = null;
            this.capitalPhase = 'idle';
            this.capitalError = this.capitalSaveError = this.capitalNotice = '';
            this.capitalExpanded = false;
            this.capitalSaving = false;
            this.capitalOffset = 0;
            this.resetCapitalForm();
            this.clearCapitalCsv();
            this.clearCapitalDrive();
        },
        resetCapitalForm() {
            const now = new Date();
            const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
            this.capitalForm = { kind: 'deposit', currency: 'THB', amount: '', fx_rate: '', occurred_at: local, note: '' };
            this.capitalDraftKey = this.capitalDraftSignature = '';
        },
        capitalMoney(value, currency, signed = false) { return this.money(value, currency, signed, currency); },
        toggleCapitalJournal() {
            this.capitalExpanded = !this.capitalExpanded;
            if (this.capitalExpanded) {
                if (!this.capitalForm.occurred_at) this.resetCapitalForm();
                this.$nextTick(() => this.$refs?.cashAmount?.focus());
            } else {
                this.clearCapitalCsv();
                this.clearCapitalDrive();
            }
        },
        async loadCapitalLedger(offset = this.capitalOffset) {
            if (this.authRole !== 'HUMAN' || !this.ownerAuthenticated) return;
            offset = Number.isInteger(offset) && offset >= 0 ? offset : this.capitalOffset;
            const serial = ++this.capitalLoadSerial, sessionId = this.ownerSessionId;
            this.capitalPhase = 'loading';
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/cash-flows?limit=50&offset=${offset}`, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store'
                });
                const data = await res.json();
                if (serial !== this.capitalLoadSerial || sessionId !== this.ownerSessionId || !this.ownerAuthenticated || this.authRole !== 'HUMAN') return;
                if (res.status === 401) { this.logout(true); return; }
                if (!res.ok || !['ready', 'needs_history', 'needs_snapshot'].includes(data.status)) throw Error(uiText("โหลดประวัติฝาก–ถอนไม่สำเร็จ กรุณาลองใหม่"));
                if (this.capitalLedger?.account_key && this.capitalLedger.account_key !== data.account_key) {
                    this.capitalOperationSerial++;
                    this.capitalSaving = false;
                    this.resetCapitalForm();
                    this.clearCapitalCsv();
                    this.clearCapitalDrive();
                    this.capitalNotice = "บัญชีอ้างอิงเปลี่ยนแล้ว กรุณาตรวจรายการก่อนบันทึก";
                }
                this.capitalLedger = data;
                this.capitalOffset = offset;
                this.capitalPhase = 'ready';
                this.capitalError = '';
            } catch (err) {
                if (serial !== this.capitalLoadSerial || sessionId !== this.ownerSessionId || !this.ownerAuthenticated || this.authRole !== 'HUMAN') return;
                this.capitalPhase = this.capitalLedger ? 'stale' : 'error';
                this.capitalError = err.message || "เชื่อมต่อประวัติฝาก–ถอนไม่สำเร็จ";
            }
        },
        cashFlowError(data) {
            return typeof data.detail === 'string' ? data.detail : uiText("ตรวจจำนวนเงิน วันที่ และ FX ให้ถูกต้อง แล้วลองใหม่");
        },
        clearCapitalDrive() {
            this.capitalDriveSerial++;
            this.capitalDrive = null;
            this.capitalDriveLink = this.capitalDriveError = '';
            this.capitalDriveBusy = null;
        },
        async requestCapitalDrive(method = 'GET', link = null) {
            if (this.capitalDriveBusy || !this.ownerAuthenticated || this.authRole !== 'HUMAN') return;
            const writing = method !== 'GET';
            const syncing = method === 'POST';
            const requestError = syncing ? "ซิงก์ Google Drive ไม่สำเร็จ กรุณาลองอีกครั้ง" : "โหลดสถานะ Google Drive ไม่สำเร็จ";
            const snapshot = this.capitalLedger?.snapshot_id;
            if (writing && (!snapshot || this.capitalPhase !== 'ready' || !this.requireActionSession())) return;

            const serial = ++this.capitalDriveSerial;
            const sessionId = this.ownerSessionId;
            const current = () => serial === this.capitalDriveSerial && sessionId === this.ownerSessionId
                && this.ownerAuthenticated && this.authRole === 'HUMAN';
            this.capitalDriveBusy = method;
            this.capitalDriveError = '';
            try {
                const path = syncing ? '/drive/sync' : '/drive';
                const response = await fetch(`${this.getApiBase()}/api/v1/trade/cash-flows${path}`, {
                    method, credentials: 'same-origin', cache: 'no-store',
                    headers: writing ? this.getActionHeaders() : this.getAuthHeaders(),
                    body: writing ? JSON.stringify({ snapshot_id: snapshot, link }) : undefined
                });
                const data = await response.json().catch(() => ({}));
                if (!current()) return;
                if (response.status === 401) {
                    if (writing) this.handleMutation401(data.detail);
                    else this.logout(true);
                    return;
                }
                if (!response.ok || !data.status) {
                    this.capitalDriveError = typeof data.detail === 'string' ? data.detail : requestError;
                    return;
                }
                this.capitalDrive = data;
                this.capitalDriveLink = data.link || '';
                if (syncing && ['synced', 'unchanged'].includes(data.status)) await this.loadCapitalLedger(0);
            } catch {
                if (current()) this.capitalDriveError = requestError;
            } finally {
                if (serial === this.capitalDriveSerial) this.capitalDriveBusy = null;
            }
        },
        openCapitalCsv() {
            this.$refs.capitalCsvPanel.open = true;
            this.$refs.capitalCsvInput.focus();
        },
        clearCapitalCsv() {
            this.capitalCsvSerial++;
            this.capitalCsvFile = this.capitalCsvPreview = this.capitalCsvResult = null;
            this.capitalCsvErrors = [];
            this.capitalCsvBusy = false;
            if (this.$refs?.capitalCsvInput) this.$refs.capitalCsvInput.value = '';
        },
        selectCapitalCsv(event) {
            this.capitalCsvSerial++;
            this.capitalCsvFile = event.target.files[0] || null;
            this.capitalCsvPreview = this.capitalCsvResult = null;
            this.capitalCsvErrors = [];
        },
        async submitCapitalCsv(confirm = false) {
            const file = this.capitalCsvFile;
            const snapshot = confirm ? this.capitalCsvPreview?.snapshot_id : this.capitalLedger?.snapshot_id;
            if (!file || !snapshot || this.capitalCsvBusy || this.capitalSaving || this.capitalPhase !== 'ready'
                || !this.ownerAuthenticated || this.authRole !== 'HUMAN') return;
            if (confirm && (!this.capitalCsvPreview?.counts.new || !this.requireActionSession())) return;

            const serial = ++this.capitalCsvSerial;
            const sessionId = this.ownerSessionId, account = this.capitalLedger.account_key;
            const operation = confirm ? ++this.capitalOperationSerial : null;
            const current = () => serial === this.capitalCsvSerial && sessionId === this.ownerSessionId
                && this.ownerAuthenticated && this.authRole === 'HUMAN' && account === this.capitalLedger?.account_key;
            this.capitalCsvBusy = true;
            this.capitalCsvErrors = [];
            this.capitalCsvResult = null;
            if (confirm) {
                this.capitalSaving = true;
                this.capitalSaveError = this.capitalNotice = '';
            } else this.capitalCsvPreview = null;
            try {
                const headers = confirm ? this.getActionHeaders() : {};
                headers['Content-Type'] = 'text/csv';
                if (this.csrfToken) headers['X-CSRF-Token'] = this.csrfToken;
                const path = confirm ? 'import' : 'import/preview';
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/cash-flows/${path}?snapshot_id=${snapshot}`, {
                    method: 'POST', credentials: 'same-origin', headers, body: file
                });
                const data = await res.json().catch(() => ({}));
                if (!current()) return;
                if (res.status === 401) { this.handleMutation401(data.detail); return; }
                if (!res.ok) {
                    this.capitalCsvErrors = data.detail?.errors || [{ message: this.cashFlowError(data) }];
                    return;
                }
                if (confirm) {
                    this.clearCapitalCsv();
                    this.capitalCsvResult = data;
                    await this.loadCapitalLedger(0);
                } else this.capitalCsvPreview = data;
            } catch (err) {
                if (current()) this.capitalCsvErrors = [{ message: "ตรวจไฟล์ CSV ไม่สำเร็จ กรุณาลองใหม่" }];
            } finally {
                if (serial === this.capitalCsvSerial) this.capitalCsvBusy = false;
                if (confirm) await this.finishCapitalOperation(operation, sessionId, account);
            }
        },
        async finishCapitalOperation(operation, sessionId, account) {
            if (operation !== this.capitalOperationSerial) return;
            try {
                if (sessionId !== this.ownerSessionId && this.ownerAuthenticated && this.authRole === 'HUMAN' && account === this.capitalLedger?.account_key) {
                    this.capitalNotice = "ยืนยันตัวตนใหม่แล้ว โปรดตรวจสอบผลรายการล่าสุดก่อนทำรายการต่อ";
                    await this.loadCapitalLedger(this.capitalOffset);
                }
            } finally {
                if (operation === this.capitalOperationSerial) this.capitalSaving = false;
            }
        },
        async saveCashFlow() {
            if (this.capitalSaving || !this.requireActionSession()) return;
            if (this.authRole !== 'HUMAN' || !this.ownerAuthenticated || this.capitalPhase !== 'ready' || !this.capitalLedger?.snapshot_id) return;
            const sessionId = this.ownerSessionId, account = this.capitalLedger.account_key;
            const operation = ++this.capitalOperationSerial;
            this.capitalSaveError = this.capitalNotice = '';
            try {
                const form = this.capitalForm;
                const occurred = new Date(form.occurred_at);
                if (!Number.isFinite(occurred.getTime()) || !form.amount || Number(form.amount) <= 0) throw Error(uiText("ระบุจำนวนเงินมากกว่า 0 และวันที่ให้ครบ"));
                const entry = { kind: form.kind, currency: form.currency, amount: String(form.amount), fx_rate: form.fx_rate === '' ? null : String(form.fx_rate), occurred_at: occurred.toISOString(), note: form.note.trim() || null };
                const signature = JSON.stringify({ account, ...entry });
                if (signature !== this.capitalDraftSignature) {
                    this.capitalDraftSignature = signature;
                    this.capitalDraftKey = window.crypto?.randomUUID?.() || `cf_${Date.now()}_${Math.random().toString(36).slice(2)}_${Math.random().toString(36).slice(2)}`;
                }
                this.capitalSaving = true;
                const body = { ...entry, snapshot_id: this.capitalLedger.snapshot_id, idempotency_key: this.capitalDraftKey };
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/cash-flows`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (operation !== this.capitalOperationSerial || sessionId !== this.ownerSessionId || !this.ownerAuthenticated || this.authRole !== 'HUMAN' || account !== this.capitalLedger?.account_key) return;
                if (res.status === 401) { this.handleMutation401(data?.detail); return; }
                if (!res.ok) throw Error(this.cashFlowError(data));
                this.resetCapitalForm();
                this.capitalNotice = "บันทึกแล้ว · กำไรเทียบตาม snapshot ล่าสุด; รายการที่ใหม่กว่าจะรอ sync";
                await this.loadCapitalLedger(0);
            } catch (err) {
                if (operation === this.capitalOperationSerial && sessionId === this.ownerSessionId && this.ownerAuthenticated && this.authRole === 'HUMAN' && account === this.capitalLedger?.account_key) this.capitalSaveError = err.message || "เชื่อมต่อไม่สำเร็จ ลองบันทึกซ้ำได้โดยไม่สร้างรายการซ้ำ";
            } finally { await this.finishCapitalOperation(operation, sessionId, account); }
        },
        async voidCashFlow(entry) {
            if (this.capitalSaving || !this.requireActionSession()) return;
            if (this.authRole !== 'HUMAN' || !this.ownerAuthenticated || this.capitalPhase !== 'ready' || !this.capitalLedger?.snapshot_id) return;
            const sessionId = this.ownerSessionId, account = this.capitalLedger.account_key;
            const operation = ++this.capitalOperationSerial;
            this.capitalSaving = true;
            this.capitalSaveError = this.capitalNotice = '';
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/cash-flows/${encodeURIComponent(entry.id)}/void`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify({ snapshot_id: this.capitalLedger.snapshot_id })
                });
                const data = await res.json();
                if (operation !== this.capitalOperationSerial || sessionId !== this.ownerSessionId || !this.ownerAuthenticated || this.authRole !== 'HUMAN' || account !== this.capitalLedger?.account_key) return;
                if (res.status === 401) { this.handleMutation401(data?.detail); return; }
                if (!res.ok) throw Error(this.cashFlowError(data));
                this.capitalNotice = "ยกเลิกรายการแล้ว โดยเก็บประวัติเดิมไว้";
                await this.loadCapitalLedger(this.capitalOffset);
            } catch (err) {
                if (operation === this.capitalOperationSerial && sessionId === this.ownerSessionId && this.ownerAuthenticated && this.authRole === 'HUMAN' && account === this.capitalLedger?.account_key) this.capitalSaveError = err.message || "ยกเลิกรายการไม่สำเร็จ";
            } finally { await this.finishCapitalOperation(operation, sessionId, account); }
        },
        setLeadersTf(tf) {
            this.leadersTf = tf;
        },
        async loadPerformanceLeaders() {
            if (!this.ownerAuthenticated) return;
            const sessionId = this.ownerSessionId;
            const serial = ++this.leadersLoadSerial;
            this.loadingLeaders = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/public/performance-leaders`, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store'
                });
                if (res.status === 401) {
                    if (this.ownerAuthenticated && sessionId === this.ownerSessionId) this.logout(true);
                    return;
                }
                if (!res.ok) throw Error(uiText("โหลดผลตอบแทนไม่สำเร็จ"));
                const data = await res.json();
                if (serial !== this.leadersLoadSerial || !this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;
                if (!res.ok || !data || data.status !== 'success' || !data.timeframes) throw Error(uiText("โหลดผลตอบแทนไม่สำเร็จ"));
                this.leadersData = data.timeframes;
                this.leadersLoadError = '';
            } catch (err) {
                if (serial !== this.leadersLoadSerial || !this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;
                this.leadersLoadError = "โหลดผลตอบแทนไม่สำเร็จ";
                console.warn("Failed to load performance leaders:", err);
            } finally {
                if (serial === this.leadersLoadSerial && sessionId === this.ownerSessionId) this.loadingLeaders = false;
            }
        },
        setSortMode(mode) {
            this.sortMode = mode;
        },
        holdingWeightPct(h) {
            if (!h) return null;
            const rawVal = h.market_value_usd;
            const rawTotal = this.summary?.total_market_value_usd;
            if (rawVal === null || rawVal === undefined || rawVal === '' || rawTotal === null || rawTotal === undefined || rawTotal === '') return null;
            const valUsd = Number(rawVal);
            const totalUsd = Number(rawTotal);
            if (!Number.isFinite(valUsd) || !Number.isFinite(totalUsd) || valUsd < 0 || totalUsd <= 0) return null;
            return Number(((valUsd / totalUsd) * 100).toFixed(2));
        },
        exportHoldingsCsv() {
            const rows = this.displayedHoldings || [];
            if (!rows.length) return '';
            const escapeCell = (raw) => {
                let s = raw === null || raw === undefined ? '' : String(raw);
                if (typeof raw === 'string' && (/^[\t\r\n]/.test(s) || /^[=+\-@]/.test(s.trimStart()))) {
                    s = `'${s}`;
                }
                if (/[",\n\r]/.test(s)) s = `"${s.replace(/"/g, '""')}"`;
                return s;
            };
            const header = ['Symbol', 'Theme', 'Currency', 'Quantity', 'Avg Cost', 'Last Price', 'Market Value', 'Market Value USD', 'Weight %', 'Unrealized PnL', 'Unrealized PnL USD', 'PnL %'];
            const lines = [header.join(',')];
            for (const h of rows) {
                const weight = this.holdingWeightPct(h);
                lines.push([
                    h.symbol, h.theme || '', h.currency || '', h.quantity ?? '',
                    h.cost_price ?? '', h.last_price ?? '', h.market_value ?? '',
                    h.market_value_usd ?? '', weight ?? '', h.unrealized_pnl ?? '', h.unrealized_pnl_usd ?? '', h.pnl_percent ?? ''
                ].map(escapeCell).join(','));
            }
            const csvText = '\uFEFF' + lines.join('\r\n');
            if (typeof document !== 'undefined' && typeof Blob !== 'undefined' && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
                const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8;' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = `kabuji-holdings-${new Date().toISOString().slice(0, 10)}.csv`;
                document.body.appendChild(a);
                a.click();
                a.remove();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
            }
            return csvText;
        },
        togglePnlSort() {
            if (this.sortMode === 'worst') {
                this.sortMode = 'best';
            } else if (this.sortMode === 'best') {
                this.sortMode = 'none';
            } else {
                this.sortMode = 'worst';
            }
        },
        valueTone(value) {
            if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value)) || Number(value) === 0) return 'value-neutral';
            return Number(value) > 0 ? 'text-emerald-400' : 'text-rose-400';
        },
        holdingQuantity(value) { return value === null || value === undefined || value === '' || !Number.isFinite(Number(value)) ? '—' : this.formatNum(value); },
        leaderEmptyText(group) {
            if (this.loadingLeaders) return uiText("กำลังโหลดผลตอบแทน…");
            if (this.leadersLoadError) return uiText("ยังยืนยันผลตอบแทนไม่ได้");
            const frame = this.leadersData?.[this.leadersTf];
            let source = group.kind === 'stocks' ? frame?.stocks : frame?.themes;
            if (!Array.isArray(source) && this.leadersTf === 'all') source = group.kind === 'stocks' ? this.holdings : this.themePerformanceList;
            if (!Array.isArray(source)) return uiText("ยังไม่มีข้อมูลช่วงเวลานี้");
            const scope = source.filter(item => !this.selectedAllocationTheme || item.theme === this.selectedAllocationTheme);
            if (scope.length && !scope.some(item => item.pnl_percent !== null && item.pnl_percent !== undefined && item.pnl_percent !== '' && Number.isFinite(Number(item.pnl_percent)))) return uiText("ยังไม่มีข้อมูลผลตอบแทนที่พร้อมใช้");
            return uiText('ไม่มี{0}ที่{1}{2}', uiText(group.kind === 'stocks' ? 'หุ้น' : 'ธีม'),
                uiText(group.gain ? 'กำไร' : 'ขาดทุน'), uiText(this.selectedAllocationTheme ? 'ในธีมนี้' : 'ในช่วงนี้'));
        },
        percent(value) {
            return value === null || value === undefined || !Number.isFinite(Number(value)) ? '—' : `${Number(value) >= 0 ? '+' : ''}${Number(value).toFixed(2)}%`;
        },
        formatNum(n) {
            return Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
        },
        async loadPortfolio() {
            if (!this.ownerAuthenticated) return;
            const sessionId = this.ownerSessionId;
            const serial = ++this.portfolioLoadSerial;
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/public/portfolio`, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store'
                });
                if (res.status === 401) {
                    if (this.ownerAuthenticated && sessionId === this.ownerSessionId) this.logout(true);
                    return;
                }
                if (!res.ok) return;
                const data = await res.json();
                if (serial !== this.portfolioLoadSerial || !this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;

                if (data && data.summary) {
                    this.summary = data.summary;
                    this.holdings = data.holdings || [];
                    if (this.holdings.length > 0 && !this.tvSymbolChosen && this.tvSymbol === 'META') {
                        this.tvSymbol = this.holdings[0].symbol;
                    }
                    this.allocationThemes = data.themes || {};
                    if (this.selectedAllocationTheme && !(this.selectedAllocationTheme in this.allocationThemes)) this.selectedAllocationTheme = null;
                    this.renderDynamicPieChart(this.allocationThemes);
                    this.updateActiveStat();
                    this.renderNavChart();
                }
            } catch (err) {
                console.error("Failed to fetch live portfolio:", err);
            }
        },
        async syncWebullNow() {
            if (!this.requireActionSession()) return;
            if (this.syncing) return;
            this.syncing = true;
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/trade/sync-now`, {
                    method: "POST",
                    credentials: 'same-origin',
                    headers: this.getActionHeaders()
                });
                const data = await res.json();
                if (res.status === 401) { this.handleMutation401(data?.detail); return; }
                if (res.ok && data && data.status === "success") {
                    await Promise.allSettled([
                        this.loadPortfolio(), this.loadNavHistory(), this.loadPerformanceLeaders(),
                        ...(this.authRole === 'HUMAN' ? [this.loadCapitalLedger()] : [])
                    ]);
                    alert(uiText("Sync สำเร็จเรียบร้อย! Snapshot ID: {0}", data.snapshot_id));
                } else {
                    alert(uiText("! การ Sync ขัดข้อง: {0}", JSON.stringify(data)));
                }
            } catch (err) {
                alert(uiText("เกิดข้อผิดพลาดในการเชื่อมต่อ: {0}", err.message));
            } finally {
                this.syncing = false;
            }
        },
        chartPalette() {
            return this.theme === 'light' ? { text: '#516c74', grid: '#cfe2e4', contrast: '#16313a' } : { text: '#94a3b8', grid: '#28464d', contrast: '#ffffff' };
        },
        renderDynamicPieChart(themesData) {
            if (typeof Chart === 'undefined') return;
            const ctx = document.getElementById('themePieChart');
            if (!ctx) return;

            const rawLabels = Object.keys(themesData);
            const values = Object.values(themesData).map(v => Number(v || 0));
            const total = values.reduce((a, b) => a + b, 0);

            const colors = [
                '#38bdf8', '#818cf8', '#34d399', '#f59e0b', '#f43f5e',
                '#a78bfa', '#2dd4bf', '#fb7185', '#fbbf24', '#60a5fa'
            ];

            if (pieChartInstance) {
                pieChartInstance.stop();
                pieChartInstance.destroy();
                pieChartInstance = null;
            }

            const pluginsList = [];
            if (window.ChartDataLabels) {
                pluginsList.push(ChartDataLabels);
            }

            pieChartInstance = new Chart(ctx, {
                type: 'doughnut',
                data: {
                    labels: rawLabels,
                    datasets: [{
                        data: values,
                        backgroundColor: rawLabels.map((name, i) => this.selectedAllocationTheme && name !== this.selectedAllocationTheme ? colors[i % colors.length] + '40' : colors[i % colors.length]),
                        borderWidth: 2,
                        borderColor: '#0f172a'
                    }]
                },
                plugins: pluginsList,
                options: {
                    onClick: (_event, elements) => {
                        if (!elements.length) return;
                        const selectedTheme = rawLabels[elements[0].index];
                        // Chart.js finishes the click before the filter replaces the chart.
                        this.$nextTick(() => {
                            if (this.ownerAuthenticated) this.selectAllocationTheme(selectedTheme);
                        });
                    },
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            callbacks: {
                                label: (context) => {
                                    const val = Number(context.raw || 0);
                                    const pct = total > 0 ? ((val / total) * 100).toFixed(1) : 0;
                                    return ` ${this.money(val, 'USD')} (${pct}%)`;
                                }
                            }
                        },
                        datalabels: {
                            color: this.chartPalette().contrast,
                            font: { weight: 'bold', size: 10 },
                            formatter: (value, ctx) => {
                                const pct = total > 0 ? ((value / total) * 100).toFixed(1) : '0';
                                return Number(pct) >= 6 ? `${pct}%` : ''; // แสดง % บนชิ้นพายเฉพาะขนาด >= 6% เพื่อความสบายตา
                            }
                        }
                    }
                }
            });
        },
        async loadNavHistory() {
            if (!this.ownerAuthenticated) return;
            const sessionId = this.ownerSessionId;
            const serial = ++this.navLoadSerial;
            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/public/nav-history`, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store'
                });
                if (res.status === 401) {
                    if (this.ownerAuthenticated && sessionId === this.ownerSessionId) this.logout(true);
                    return;
                }
                if (!res.ok) return;
                const data = await res.json();
                if (serial !== this.navLoadSerial || !this.ownerAuthenticated || sessionId !== this.ownerSessionId) return;
                if (data && data.snapshots) {
                    this.rawNavData = data.snapshots;
                    this.navTimeframes = data.timeframes || {};
                } else if (Array.isArray(data)) {
                    this.rawNavData = data;
                    this.navTimeframes = {};
                }
                this.updateActiveStat();
                this.renderNavChart();
            } catch(err) {
                console.error("Failed to load nav history:", err);
            }
        },
        async setTimeframe(tf) {
            this.selectedTf = tf;
            this.updateActiveStat();
            await this.$nextTick();
            this.renderNavChart();
        },
        async setChartViewMode(mode) {
            this.chartViewMode = mode;
            await this.$nextTick();
            this.renderNavChart();
        },
        updateActiveStat() {
            const filtered = this.getFilteredNavData();
            const start = filtered.length ? this.currencyValue(filtered[0].market_value, filtered[0].currency || 'THB') : null;
            const last = filtered.at(-1);
            const latest = last ? this.currencyValue(last.market_value, last.currency || 'THB') : null;
            const diff = start !== null && latest !== null ? latest - start : null;
            this.activeStat = { start_val: start, latest_val: latest, diff_amount: diff,
                diff_pct: diff !== null && start > 0 ? Number((diff / start * 100).toFixed(2)) : null };
        },
        getFilteredNavData() {
            if (!this.rawNavData || this.rawNavData.length === 0) return [];
            if (this.selectedTf === 'ALL') return this.rawNavData;

            const daysMap = { '7D': 7, '30D': 30, '6M': 180, '1Y': 365 };
            const days = daysMap[this.selectedTf] || 30;

            const latestTime = new Date(this.rawNavData[this.rawNavData.length - 1].timestamp).getTime();
            const cutoff = latestTime - (days * 24 * 60 * 60 * 1000);

            const filtered = this.rawNavData.filter(item => new Date(item.timestamp).getTime() >= cutoff);
            return filtered.length > 0 ? filtered : this.rawNavData;
        },
        renderNavChart() {
            if (typeof Chart === 'undefined') return;
            const ctx = document.getElementById('navTrendChart');
            if (!ctx) return;
            const filtered = this.getFilteredNavData();
            const existing = Chart.getChart(ctx);
            if (!filtered.length) {
                existing?.destroy();
                if (navChartInstance && navChartInstance !== existing) navChartInstance.destroy();
                navChartInstance = null;
                return;
            }
            const pct = this.chartViewMode === 'pct';
            const values = filtered.map(item => pct
                ? (item.diff_pct === null || item.diff_pct === undefined || !Number.isFinite(Number(item.diff_pct)) ? null : Number(item.diff_pct))
                : this.currencyValue(item.market_value, item.currency || 'THB'));
            const labels = filtered.map(item => {
                const date = item.date || item.timestamp?.slice(0, 10) || '';
                const [year, month, day] = date.split('-');
                return day ? `${Number(day)}/${Number(month)}${this.selectedTf === 'ALL' || this.selectedTf === '1Y' ? '/' + year.slice(-2) : ''}` : date;
            });
            const palette = this.chartPalette();
            const dataset = pct ? {
                label: uiText("เปลี่ยนแปลงมูลค่าหุ้น (%)"), data: values,
                backgroundColor: values.map(value => value >= 0 ? '#10b981' : '#f43f5e'),
                borderRadius: 3, maxBarThickness: 32, minBarLength: 0,
            } : {
                label: uiText("มูลค่าหุ้น ({0})", this.currencyMode), data: values,
                borderColor: '#38bdf8', backgroundColor: 'rgba(56,189,248,.08)', fill: true,
                tension: .15, spanGaps: false, pointRadius: filtered.length > 40 ? 0 : 2,
                pointHoverRadius: 5, pointHitRadius: 16,
            };
            const options = {
                responsive: true, maintainAspectRatio: false, animation: false,
                interaction: { mode: 'index', intersect: false },
                plugins: {
                    datalabels: { display: false }, legend: { display: false },
                    tooltip: { callbacks: {
                        title: contexts => { const item = filtered[contexts[0]?.dataIndex]; return item?.date || item?.timestamp || ''; },
                        label: context => {
                            const item = filtered[context.dataIndex];
                            return pct ? [
                                " " + uiText("เปลี่ยนแปลงมูลค่า: {0}", this.percent(item.diff_pct)),
                                " " + uiText("ส่วนต่าง: {0}", this.money(item.diff_val, item.currency || 'THB', true)),
                                " " + uiText("มูลค่าหุ้น: {0}", this.money(item.market_value, item.currency || 'THB')),
                            ] : " " + uiText("มูลค่าหุ้น: {0}", this.money(context.raw, this.currencyMode));
                        },
                    } },
                },
                scales: {
                    y: { grid: { color: palette.grid }, ticks: { color: palette.text, maxTicksLimit: 6,
                        callback: value => pct ? `${Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 })}%`
                            : `${this.currencyMode === 'THB' ? '฿' : '$'}${Number(value).toLocaleString(undefined, { notation: 'compact', maximumFractionDigits: 1 })}` } },
                    x: { grid: { display: false }, ticks: { color: palette.text, autoSkip: true, maxTicksLimit: 6, maxRotation: 0, font: { size: 10 } } },
                },
            };
            try {
                if (existing && existing === navChartInstance && existing.config.type === (pct ? 'bar' : 'line')) {
                    existing.data = { labels, datasets: [dataset] };
                    existing.options = options;
                    existing.update('none');
                } else {
                    existing?.destroy();
                    if (navChartInstance && navChartInstance !== existing) navChartInstance.destroy();
                    navChartInstance = new Chart(ctx, { type: pct ? 'bar' : 'line', data: { labels, datasets: [dataset] }, options });
                }
            } catch (err) { console.error('renderNavChart error:', err); }
        }
    }
};
