const { createApp } = Vue;
const uiLanguage = Vue.ref ? Vue.ref(window.KabujiUI?.language || 'th') : { value: 'th' };
const uiText = (source, ...values) => window.KabujiUI?.translate(uiLanguage.value, source, ...values) ??
    (values.length ? source.replace(/\{(\d+)\}/g, (match, index) => index < values.length ? String(values[index]) : match) : source);
let headerResizeObserver = null;

createApp({
    data() {
        const entry = typeof document !== 'undefined' ? document.getElementById?.('app')?.dataset : null;
        const workspaceMode = entry?.workspace || 'combined';
        const isPaper = workspaceMode === 'playground';
        const account = dashboardAccount.data();
        const menu = [
            { id: 'overview', icon: '📊', label: 'ภาพรวม', fullLabel: 'ภาพรวมพอร์ต (Overview)', mobileLabel: 'ภาพรวม' },
            { id: 'trade', icon: '⚡', label: 'Trade Desk', fullLabel: 'โต๊ะส่งคำสั่ง & กราฟ (Trade Desk)', mobileLabel: 'คำสั่ง' },
            { id: 'muse', icon: '🤖', label: isPaper ? 'พอร์ตจำลอง' : 'AI Main', fullLabel: isPaper ? 'พอร์ตจำลอง' : 'พอร์ต AI Main', mobileLabel: isPaper ? 'พอร์ตจำลอง' : 'พอร์ตAI' },
            { id: 'journal', icon: '📰', label: isPaper ? 'Journal' : 'ข่าวหุ้นในพอร์ต', fullLabel: isPaper ? 'Journal พอร์ตจำลอง' : 'ข่าวหุ้นในพอร์ต (Portfolio News)', mobileLabel: isPaper ? 'Journal' : 'ข่าวหุ้น' },
            { id: 'vault', icon: '⚙️', label: 'ตั้งค่า', fullLabel: 'ตั้งค่าและสถานะระบบ', mobileLabel: 'ตั้งค่า' }
        ];
        return {
            ...account,
            ...dashboardLiveOrders.data(),
            ...dashboardTrade.data(),
            ...dashboardAi.data(workspaceMode),
            ...dashboardNews.data(),
            ...dashboardSession.data(),
            workspaceMode,
            playgroundHref: entry?.playgroundHref || '/dashboard/playground',
            accountHref: entry?.accountHref || '/dashboard/',
            currencyMode: isPaper ? 'USD' : account.currencyMode,
            journalSubView: isPaper ? 'agent_journal' : 'news',
            guestFeatures: isPaper ? [
                { id: 'muse', icon: '🧪', label: 'พอร์ตจำลอง', description: 'ดูยอดจำลอง ตำแหน่ง และผลการทดลอง', action: 'เปิดพอร์ตจำลอง' },
                { id: 'journal', icon: '📓', label: 'Journal', description: 'ดูบันทึกการตัดสินใจของพอร์ตจำลอง', action: 'เปิด Journal' }
            ] : [
                { id: 'overview', icon: '📊', label: 'บัญชีของฉัน', description: 'ภาพรวม หุ้น และกราฟพอร์ตส่วนตัว', action: 'เปิดดูพอร์ต' },
                { id: 'capital', icon: '💰', label: 'เงินต้นและกำไร', description: 'บันทึกฝาก–ถอน และเทียบยอด THB / USD', action: 'เริ่มใช้สมุดเงินต้น' },
                { id: 'muse', icon: '🤖', label: 'AI Main', description: 'ดูสถานะ คำสั่ง และการตั้งค่าพอร์ต AI', action: 'เปิดพอร์ต AI' },
                { id: 'journal', icon: '📰', label: 'ข่าวหุ้นและบันทึก', description: 'อ่านข่าวที่เกี่ยวกับหุ้นในพอร์ตและ Journal', action: 'เปิดข่าวในพอร์ต' },
            ],
            refreshInterval: null,
            refreshInFlight: false,
            currentTab: isPaper ? 'muse' : 'overview',
            activeTab: 'personal', // backward compatibility
            publicTab: 'portfolio', // backward compatibility
            isMenuOpen: false,
            savedBodyOverflow: null,
            menuReturnFocusEl: null,
            isCommandPaletteOpen: false,
            commandQuery: '',
            commandActiveIndex: 0,
            commandReturnFocusEl: null,
            boundGlobalKeydown: null,
            theme: window.KabujiPreferences.getDisplay('theme') || 'dark',
            privacyRememberDraft: false,
            privacyTradingViewDraft: false,
            privacySaveFailed: false,
            browserTradingViewAllowed: !isPaper && window.KabujiPreferences.tradingViewAllowed(),
            mainNavItems: isPaper ? menu.filter(item => item.id !== 'overview' && item.id !== 'trade') : menu
        };
    },
    computed: {
        isPlayground() { return this.workspaceMode === 'playground'; },
        uiLanguage() { return uiLanguage.value; },
        displayLocale() { return this.uiLanguage === 'en' ? 'en-US' : 'th-TH'; },
        overviewSnapshotTime() {
            if (!this.ownerAuthenticated || !this.summary?.updated_at) return '';
            const d = new Date(this.summary.updated_at);
            if (Number.isNaN(d.getTime())) return '';
            return d.toLocaleString(this.displayLocale, {
                timeZone: 'Asia/Bangkok',
                calendar: 'gregory',
                year: 'numeric',
                month: 'short',
                day: 'numeric',
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit',
                hourCycle: 'h23'
            });
        },
        ...dashboardAccount.computed,
        ...dashboardTrade.computed,
        ...dashboardAi.computed,
        ...dashboardSession.computed,
        availableCommands() {
            const items = (this.mainNavItems || []).map(item => ({
                id: 'tab-' + item.id,
                label: this.t(item.fullLabel || item.label),
                hint: this.t('หน้า'),
                keywords: `${item.id} ${item.label} ${item.fullLabel || ''}`.toLowerCase(),
                run: () => this.selectMainTab(item.id)
            }));
            items.push({
                id: 'toggle-theme',
                label: this.theme === 'dark' ? this.t('สลับเป็นธีมสว่าง (Light)') : this.t('สลับเป็นธีมมืด (Dark)'),
                hint: this.t('ธีม'),
                keywords: 'theme dark light ธีม มืด สว่าง',
                run: () => this.toggleTheme()
            });
            if (!this.isPlayground) {
                items.push({
                    id: 'toggle-currency',
                    label: this.t('สลับสกุลเงิน (THB / USD)'),
                    hint: this.currencyMode,
                    keywords: 'currency thb usd สกุลเงิน บาท ดอลลาร์',
                    run: () => this.toggleCurrency()
                });
            }
            items.push({
                id: 'toggle-language',
                label: this.uiLanguage === 'th' ? 'Switch to English' : 'เปลี่ยนเป็นภาษาไทย',
                hint: this.uiLanguage.toUpperCase(),
                keywords: 'language lang en th ภาษา ไทย อังกฤษ',
                run: () => this.toggleLanguage()
            });
            if (this.ownerAuthenticated) {
                items.push({
                    id: 'refresh-dashboard',
                    label: this.t('รีเฟรชข้อมูลพอร์ตทั้งหมด'),
                    hint: this.t('รีเฟรชข้อมูล'),
                    keywords: 'refresh reload sync รีเฟรช โหลด',
                    run: () => this.refreshDashboard()
                });
                if (!this.isPlayground && (this.displayedHoldings || []).length) {
                    items.push({
                        id: 'export-csv',
                        label: this.t('ส่งออกหุ้นที่ถือเป็น CSV'),
                        hint: 'CSV',
                        keywords: 'export csv download ส่งออก หุ้น',
                        run: () => this.exportHoldingsCsv()
                    });
                }
                for (const h of (this.holdings || []).slice(0, 25)) {
                    const sym = String(h.symbol || '').trim().toUpperCase();
                    if (!sym) continue;
                    items.push({
                        id: 'chart-' + sym,
                        label: `${sym} — ${this.t('เปิดกราฟ TradingView')}`,
                        hint: h.theme || this.t('Chart'),
                        keywords: `${sym.toLowerCase()} ${String(h.theme || '').toLowerCase()} chart กราฟ`,
                        run: () => this.selectSymbolForChart(sym)
                    });
                }
            }
            return items;
        },
        filteredCommands() {
            const q = (this.commandQuery || '').trim();
            const qLower = q.toLowerCase();
            const base = this.availableCommands || [];
            if (!qLower) return base.slice(0, 12);
            const matched = base.filter(cmd =>
                cmd.label.toLowerCase().includes(qLower) || cmd.keywords.includes(qLower)
            );
            const sym = q.toUpperCase();
            if (!this.isPlayground && this.ownerAuthenticated && /^[A-Z0-9._!/-]{1,16}$/.test(sym) && !matched.some(c => c.id === 'chart-' + sym)) {
                matched.push({
                    id: 'chart-custom-' + sym,
                    label: `${sym} — ${this.t('เปิดกราฟ TradingView')}`,
                    hint: this.t('สัญลักษณ์หุ้น'),
                    keywords: sym.toLowerCase(),
                    run: () => this.selectSymbolForChart(sym)
                });
            }
            return matched.slice(0, 12);
        }
    },
    watch: {
        currentTab(tab) {
            if (tab !== 'trade') {
                this.tvChartOpen = false;
                this.closeTvSymbolPicker();
            }
        },
        commandQuery() {
            this.commandActiveIndex = 0;
        }
    },
    async mounted() {
        this.observeHeaderHeight();
        if (typeof document !== 'undefined' && document.documentElement) {
            document.documentElement.dataset.theme = this.theme === 'light' ? 'light' : 'dark';
        }
        const dismissPreloader = () => {
            const el = document.getElementById('app-preloader');
            if (el && !el.classList.contains('fade-out')) {
                el.classList.add('fade-out');
                setTimeout(() => { if (el && el.parentNode) el.remove(); }, 400);
            }
        };

        // Safety timeout for preloader in case of network issues
        setTimeout(() => {
            const btn = document.getElementById('preloader-reload-btn');
            if (btn && document.getElementById('app-preloader')) {
                btn.classList.remove('hidden');
            }
        }, 6000);

        // Passive viewing never extends action privileges. Background tabs are
        // checked again on focus as well as by the timer.
        this.sessionCheckInterval = setInterval(() => this.checkSessionClock(), 1000);
        window.addEventListener('focus', this.checkSessionClock);
        window.addEventListener('storage', this.syncTradingViewPreference);
        this.boundTouchActivity = () => this.touchOwnerKeepalive();
        window.addEventListener('pointerdown', this.boundTouchActivity, { passive: true });
        window.addEventListener('keydown', this.boundTouchActivity, { passive: true });
        this.boundGlobalKeydown = (e) => this.handleGlobalKeydown(e);
        window.addEventListener('keydown', this.boundGlobalKeydown);
        this.refreshInterval = setInterval(() => this.refreshDashboard(), 60000);

        try {
            // Check server-backed Google owner session via /auth/me before fetching private portfolio endpoints.
            const authed = await this.checkInitialAuth({ redirectOnFail: false });
            if (!authed) return;
            if (this.isPlayground) {
                this.initResearchJournal();
                this.loadMuseData();
                this.restoreFeatureDestination();
                return;
            }
            this.loadAgentLiveOrders();

            try {
                await this.loadPortfolio();
            } catch(e) { console.warn("Portfolio load error:", e); }

            try {
                await this.loadNavHistory();
            } catch(e) { console.warn("Nav history error:", e); }

            if (this.batchList && this.batchList.length > 0 && this.batchList[0].price === 0) {
                this.fetchPriceForOrder(this.batchList[0]);
            }

            // Load multi-timeframe performance leaders in background
            this.loadPerformanceLeaders();

        // Initialize Autonomous Research Journal & Portfolio News Panels
        try {
            this.initResearchJournal();
        } catch(e) { console.warn("Research journal panel init error:", e); }
        try {
            this.initPortfolioNews();
        } catch(e) { console.warn("Portfolio news panel init error:", e); }

            // Load market AI status (requires owner read session)
            this.fetchPublicAiStatus();

            // Load internal ledger data for authenticated owner
            if (this.ownerAuthenticated && this.authRole !== 'PUBLIC') {
                this.loadMuseData();
            }
            this.restoreFeatureDestination();
        } finally {
            dismissPreloader();
            if (window.location.hash === '#cookie-settings') this.openBrowserPrivacy();
        }
    },
    beforeUnmount() {
        if (headerResizeObserver) headerResizeObserver.disconnect();
        clearInterval(this.sessionCheckInterval);
        clearInterval(this.refreshInterval);
        window.removeEventListener('focus', this.checkSessionClock);
        window.removeEventListener('storage', this.syncTradingViewPreference);
        if (this.boundTouchActivity) {
            window.removeEventListener('pointerdown', this.boundTouchActivity);
            window.removeEventListener('keydown', this.boundTouchActivity);
        }
        if (this.boundGlobalKeydown) {
            window.removeEventListener('keydown', this.boundGlobalKeydown);
        }
        if (this.isCommandPaletteOpen) this.closeCommandPalette({ restoreFocus: false });
        if (pieChartInstance) pieChartInstance.destroy();
        if (navChartInstance) navChartInstance.destroy();
        if (museEquityChartInstance) museEquityChartInstance.destroy();
        if (this.researchJournalPanel) this.researchJournalPanel.destroy();
        if (this.portfolioNewsPanel) this.portfolioNewsPanel.destroy();
        if (this.isMenuOpen) this.closeNavMenu({ restoreFocus: false });
        else this._restoreBodyOverflow();
    },
    methods: {
        t: uiText,
        toggleLanguage() {
            if (!window.KabujiUI) return;
            uiLanguage.value = window.KabujiUI.setLanguage(this.uiLanguage === 'th' ? 'en' : 'th');
            this.researchJournalPanel?.refreshLabels();
            this.portfolioNewsPanel?.render();
            if (this.ownerAuthenticated) {
                this.$nextTick(() => {
                    this.renderMuseEquityChart();
                    if (this.isPlayground) return;
                    this.renderNavChart();
                });
            }
        },
        ...dashboardAccount.methods,
        ...dashboardLiveOrders.methods,
        ...dashboardTrade.methods,
        ...dashboardAi.methods,
        ...dashboardNews.methods,
        ...dashboardSession.methods,
        observeHeaderHeight() {
            if (typeof document === 'undefined') return;
            const header = document.querySelector('.kabuji-header');
            if (!header) return;
            const update = () => document.documentElement.style.setProperty('--kabuji-header-height', header.getBoundingClientRect().height + 'px');
            update();
            if (typeof ResizeObserver !== 'undefined') {
                headerResizeObserver = new ResizeObserver(update);
                headerResizeObserver.observe(header);
            }
        },
        toggleTheme() {
            this.theme = this.theme === 'dark' ? 'light' : 'dark';
            if (typeof document !== 'undefined' && document.documentElement) {
                document.documentElement.dataset.theme = this.theme;
            }
            window.KabujiPreferences.setDisplay('theme', this.theme);
            this.renderDynamicPieChart(this.allocationThemes);
            this.renderNavChart();
            this.renderMuseEquityChart();
        },
        openBrowserPrivacy() {
            this.privacyRememberDraft = window.KabujiPreferences.remembersDisplay();
            this.syncTradingViewPreference();
            this.privacyTradingViewDraft = this.browserTradingViewAllowed;
            this.privacySaveFailed = false;
            this.$refs.privacyDialog.showModal();
        },
        saveBrowserPrivacy(essentialOnly = false) {
            const preferences = window.KabujiPreferences;
            const rememberDisplay = !essentialOnly && this.privacyRememberDraft;
            const allowTradingView = !essentialOnly && this.privacyTradingViewDraft;
            const displaySaved = preferences.setDisplayMemory(rememberDisplay, {
                theme: this.theme,
                language: this.uiLanguage,
                currency: this.isPlayground ? undefined : this.currencyMode
            });
            const chartSaved = (this.isPlayground && !essentialOnly) || preferences.setTradingViewAllowed(allowTradingView);
            this.syncTradingViewPreference();
            if (!allowTradingView) this.tvChartOpen = false;
            this.privacySaveFailed = !displaySaved || !chartSaved;
            if (!this.privacySaveFailed) this.$refs.privacyDialog.close();
        },
        syncTradingViewPreference() {
            if (this.isPlayground) return;
            const allowed = window.KabujiPreferences.tradingViewAllowed();
            if (this.browserTradingViewAllowed && !allowed) this.tvChartOpen = false;
            this.browserTradingViewAllowed = allowed;
        },
        openNavMenu() {
            if (this.workspaceDrawerOpen) this.closeWorkspaceDrawer();
            const active = typeof document !== 'undefined' ? document.activeElement : null;
            const trigger = (this.$refs && this.$refs.menuTrigger) ? this.$refs.menuTrigger : null;
            const opener = (active && typeof document !== 'undefined' && active !== document.body && active !== document.documentElement)
                ? active
                : trigger;
            if (!this.isMenuOpen && typeof document !== 'undefined' && document.body) {
                this.savedBodyOverflow = document.body.style.overflow;
                document.body.style.overflow = 'hidden';
            }
            this.menuReturnFocusEl = opener;
            this.isMenuOpen = true;
            if (typeof this.$nextTick === 'function') {
                this.$nextTick(() => {
                    const dlg = this.$refs && this.$refs.navDrawer;
                    if (dlg && typeof dlg.showModal === 'function' && !dlg.open) {
                        dlg.showModal();
                    }
                    const closeBtn = this.$refs && this.$refs.menuCloseBtn;
                    if (closeBtn && typeof closeBtn.focus === 'function') {
                        closeBtn.focus();
                    }
                });
            }
        },
        _restoreBodyOverflow() {
            if (this.savedBodyOverflow !== null && typeof document !== 'undefined' && document.body) {
                document.body.style.overflow = this.savedBodyOverflow;
                this.savedBodyOverflow = null;
            }
        },
        closeNavMenu(options = {}) {
            const restoreFocus = options.restoreFocus !== false;
            this.isMenuOpen = false;
            const dlg = this.$refs && this.$refs.navDrawer;
            if (dlg && dlg.open && typeof dlg.close === 'function') {
                dlg.close();
            }
            this._restoreBodyOverflow();
            if (restoreFocus) {
                const target = (this.menuReturnFocusEl && this.menuReturnFocusEl.isConnected !== false)
                    ? this.menuReturnFocusEl
                    : (this.$refs && this.$refs.menuTrigger ? this.$refs.menuTrigger : null);
                this.menuReturnFocusEl = null;
                if (target && typeof target.focus === 'function') {
                    target.focus();
                }
            } else {
                this.menuReturnFocusEl = null;
            }
        },
        onNativeDialogClose() {
            if (this.isMenuOpen) {
                this.closeNavMenu({ restoreFocus: true });
            } else {
                this._restoreBodyOverflow();
            }
        },
        toggleNavMenu() {
            if (this.isMenuOpen) {
                this.closeNavMenu({ restoreFocus: true });
            } else {
                this.openNavMenu();
            }
        },
        onDrawerBackdropClick(event) {
            const dlg = this.$refs && this.$refs.navDrawer;
            if (dlg && event && event.target === dlg) {
                this.closeNavMenu({ restoreFocus: true });
            }
        },
        _trapDialogFocus(event, dlg) {
            if (!event || event.key !== 'Tab') return;
            if (!dlg || typeof dlg.querySelectorAll !== 'function') return;
            const focusables = Array.from(
                dlg.querySelectorAll('button:not([disabled]), a[href], area[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
            ).filter((el) => el.offsetParent !== null || (typeof el.getClientRects === 'function' && el.getClientRects().length > 0));
            if (focusables.length === 0) return;
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = typeof document !== 'undefined' ? document.activeElement : null;
            const inside = Boolean(active) && (typeof dlg.contains === 'function' ? dlg.contains(active) : focusables.includes(active));
            if (event.shiftKey) {
                if (active === first || !inside) {
                    event.preventDefault?.();
                    last.focus?.();
                }
            } else if (active === last || !inside) {
                event.preventDefault?.();
                first.focus?.();
            }
        },
        onMenuKeydown(event) {
            this._trapDialogFocus(event, this.$refs && this.$refs.navDrawer);
        },
        onCommandPaletteKeydown(event) {
            this._trapDialogFocus(event, this.$refs && this.$refs.commandPaletteDialog);
        },
        handleGlobalKeydown(e) {
            if (!e) return;
            if ((e.ctrlKey || e.metaKey) && String(e.key || '').toLowerCase() === 'k') {
                e.preventDefault?.();
                if (this.isCommandPaletteOpen) this.closeCommandPalette();
                else this.openCommandPalette();
                return;
            }
            if (
                e.key === '/' &&
                !e.ctrlKey && !e.metaKey && !e.altKey &&
                this.currentTab === 'overview' &&
                !this.isCommandPaletteOpen &&
                !this.isMenuOpen &&
                !this.workspaceDrawerOpen &&
                !this.showLoginModal
            ) {
                const target = e.target;
                const tag = String(target?.tagName || '').toUpperCase();
                const isEditable = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' ||
                    Boolean(target?.isContentEditable) ||
                    (typeof target?.getAttribute === 'function' && target.getAttribute('contenteditable') !== null && target.getAttribute('contenteditable') !== 'false') ||
                    (typeof target?.closest === 'function' && Boolean(target.closest('[contenteditable]:not([contenteditable="false"])')));
                if (isEditable) return;
                if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
                    const searchInput = document.querySelector('[data-testid="holdings-search-input"]');
                    if (searchInput && typeof searchInput.focus === 'function') {
                        e.preventDefault?.();
                        searchInput.focus();
                    }
                }
            }
        },
        selectMainTab(tabId) {
            if (!this.mainNavItems.some(item => item.id === tabId)) return;
            if (!this.ownerAuthenticated && tabId !== 'overview') {
                if (this.isMenuOpen) this.closeNavMenu({ restoreFocus: false });
                this.redirectToOwnerLogin({ next: this.featureDestination(tabId) });
                return;
            }
            this.analyticsActive = false;
            if (tabId === 'journal') {
                if (this.isMenuOpen) {
                    this.closeNavMenu({ restoreFocus: false });
                }
                if (this.isPlayground) this.openJournalTab();
                else this.openNewsTab();
                return;
            }
            if (this.isMenuOpen) {
                this.closeNavMenu({ restoreFocus: true });
            }
            this.currentTab = tabId;
            if (tabId === 'vault' && this.actionSessionActive && !this.isPlayground) this.loadVaultStatus();
        },
        featureDestination(feature) {
            if (this.isPlayground) {
                const tab = this.mainNavItems.some(item => item.id === feature) ? feature : 'muse';
                return '/dashboard/playground?tab=' + tab;
            }
            if (feature === 'capital') return '/dashboard/?tab=overview&section=capital';
            const tab = this.mainNavItems.some(item => item.id === feature) ? feature : 'overview';
            return '/dashboard/?tab=' + tab;
        },
        openGuestFeature(feature) {
            this.redirectToOwnerLogin({ next: this.featureDestination(feature) });
        },
        restoreFeatureDestination() {
            if (!this.ownerAuthenticated || typeof window === 'undefined' || typeof URLSearchParams === 'undefined') return;
            const params = new URLSearchParams(window.location.search || '');
            const tab = params.get('tab');
            if (this.mainNavItems.some(item => item.id === tab)) this.selectMainTab(tab);
            if (!this.isPlayground && params.get('section') === 'capital' && (!tab || tab === 'overview')) this.capitalExpanded = true;
        },
        openCommandPalette() {
            if (this.isMenuOpen) this.closeNavMenu({ restoreFocus: false });
            const active = typeof document !== 'undefined' ? document.activeElement : null;
            const trigger = (this.$refs && this.$refs.cmdTrigger) ? this.$refs.cmdTrigger : null;
            this.commandReturnFocusEl = (active && typeof document !== 'undefined' && active !== document.body && active !== document.documentElement) ? active : trigger;
            this.commandQuery = '';
            this.commandActiveIndex = 0;
            this.isCommandPaletteOpen = true;
            if (typeof this.$nextTick === 'function') {
                this.$nextTick(() => {
                    const dlg = this.$refs && this.$refs.commandPaletteDialog;
                    if (dlg && typeof dlg.showModal === 'function' && !dlg.open) dlg.showModal();
                    const inp = this.$refs && this.$refs.commandInput;
                    if (inp && typeof inp.focus === 'function') inp.focus();
                });
            }
        },
        closeCommandPalette(options = {}) {
            const restoreFocus = options.restoreFocus !== false;
            this.isCommandPaletteOpen = false;
            const dlg = this.$refs && this.$refs.commandPaletteDialog;
            if (dlg && dlg.open && typeof dlg.close === 'function') dlg.close();
            if (restoreFocus) {
                const target = (this.commandReturnFocusEl && this.commandReturnFocusEl.isConnected !== false)
                    ? this.commandReturnFocusEl
                    : (this.$refs && this.$refs.cmdTrigger ? this.$refs.cmdTrigger : null);
                this.commandReturnFocusEl = null;
                if (target && typeof target.focus === 'function') target.focus();
            } else {
                this.commandReturnFocusEl = null;
            }
        },
        onCommandPaletteNativeClose() {
            if (this.isCommandPaletteOpen) this.closeCommandPalette({ restoreFocus: true });
        },
        onCommandBackdropClick(event) {
            const dlg = this.$refs && this.$refs.commandPaletteDialog;
            if (dlg && event && event.target === dlg) this.closeCommandPalette({ restoreFocus: true });
        },
        moveCommandSelection(delta) {
            const list = this.filteredCommands || [];
            if (!list.length) { this.commandActiveIndex = 0; return; }
            const next = (this.commandActiveIndex + delta + list.length) % list.length;
            this.commandActiveIndex = next;
        },
        executeCommand(cmd) {
            if (!cmd || typeof cmd.run !== 'function') return;
            this.closeCommandPalette({ restoreFocus: false });
            cmd.run();
        },
        executeSelectedCommand() {
            const list = this.filteredCommands || [];
            const cmd = list[this.commandActiveIndex] || list[0];
            if (cmd) this.executeCommand(cmd);
        },
        async refreshDashboard() {
            if (this.refreshInFlight || (typeof document !== 'undefined' && document.hidden) || !this.ownerAuthenticated) return;
            this.refreshInFlight = true;
            try {
                if (this.isPlayground) await this.loadMuseData();
                else await Promise.allSettled([
                    this.loadPortfolio(), this.loadNavHistory(), this.loadPerformanceLeaders(),
                    this.fetchPublicAiStatus(true), this.loadMuseData(), this.loadAgentLiveOrders(),
                ]);
            } finally { this.refreshInFlight = false; }
        },
        getApiBase() {
            return (window.location.origin && window.location.origin.startsWith("http")) ? window.location.origin : "http://127.0.0.1:8000";
        }
    }
}).mount('#app');
