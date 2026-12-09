const TV_COMMON_STOCKS = [
    'AAPL', 'ANET', 'AMAT', 'AMD', 'AMZN', 'ARM', 'AVGO', 'GOOG', 'GOOGL', 'META',
    'MSFT', 'NVDA', 'PLTR', 'QQQ', 'SPY', 'TSLA', 'VOO',
];
const TV_CRYPTO = [
    { symbol: 'BTCUSD', detail: 'Bitcoin', aliases: ['BTC', 'XBT'] },
    { symbol: 'ETHUSD', detail: 'Ethereum', aliases: ['ETH'] },
    { symbol: 'SOLUSD', detail: 'Solana', aliases: ['SOL'] },
    { symbol: 'XRPUSD', detail: 'XRP', aliases: ['XRP'] },
    { symbol: 'ADAUSD', detail: 'Cardano', aliases: ['ADA'] },
    { symbol: 'DOGEUSD', detail: 'Dogecoin', aliases: ['DOGE'] },
];
const TV_SYMBOL_PATTERN = /^(?:[A-Z0-9_]+:)?[A-Z0-9][A-Z0-9._!/-]*$/;
const TV_MARKET_LIMIT = 12;

const dashboardTrade = {
    data() {
        return {
            batchList: [
                { symbol: "NVDA", side: "BUY", order_type: "LIMIT", price: 0.0, qty: 1.0, searchingPrice: false, priceMsg: '', priceError: false }
            ],
            tvSymbol: 'META',
            tvSymbolChosen: false,
            tvSearchQuery: '',
            tvFocusedSymbol: '',
            tvMarketTickers: null,
            tvCatalogLoading: false,
            tvInterval: 'D',
            tvStyle: '1',
            tvChartOpen: false,
            showSearchResults: false,
            batchMode: 'custom',
            selectedThemeToTrade: '',
            themeTradeAction: 'SELL_ALL',
            liquidateOrderType: 'LIMIT',
            showBatchConfirmModal: false,
            batchConfirmText: '',
            batchSubmitting: false,
            batchResult: null,
            isDryRun: true
        };
    },
    computed: {
        tradingViewUrl() {
            const chart = new URL('https://www.tradingview.com/widgetembed/');
            chart.search = new URLSearchParams({
                locale: this.uiLanguage === 'en' ? 'en' : 'th_TH',
                hideideas: '1',
                overrides: '{}',
                enabled_features: '[]',
                disabled_features: '[]'
            });
            const cryptoPair = TV_CRYPTO.find(pair => pair.symbol === this.tvSymbol);
            // Thai DR symbols such as RKLB23 use the US ticker in TradingView.
            const symbol = cryptoPair ? `COINBASE:${cryptoPair.symbol}`
                : this.tvSymbol.match(/^([A-Z]+)\d{2}[A-Z]?$/)?.[1] ?? this.tvSymbol;
            chart.hash = encodeURIComponent(JSON.stringify({
                frameElementId: 'tvChartFrame',
                symbol,
                interval: this.tvInterval,
                style: this.tvStyle,
                theme: this.theme,
                timezone: 'Asia/Bangkok',
                hide_side_toolbar: '0',
                allow_symbol_change: '1',
                withdateranges: '1',
                doNotStoreSettings: '1',
                studies: ['RSI@tv-basicstudies', 'MACD@tv-basicstudies', 'MAExp@tv-basicstudies'].join('\u001f')
            }));
            return chart.href;
        },
        tvHoldingSymbols() {
            const holdings = new Map();
            for (const holding of this.holdings ?? []) {
                const symbol = holding.symbol?.trim().toUpperCase();
                if (symbol && !holdings.has(symbol)) holdings.set(symbol, { symbol, detail: holding.theme });
            }
            return [...holdings.values()].sort((a, b) => a.symbol.localeCompare(b.symbol));
        },
        tvSearchTerm() {
            return this.tvSearchQuery.trim().toUpperCase();
        },
        tvSymbolGroups() {
            const query = this.tvSearchTerm;
            const held = this.tvHoldingSymbols.filter(item => item.symbol.includes(query)
                || (query.length > 1 && item.detail?.toUpperCase().includes(query)));
            held.sort((a, b) => Number(b.symbol.startsWith(query)) - Number(a.symbol.startsWith(query)));
            const groups = [{ key: 'held', label: 'หุ้นในพอร์ต', options: held }];
            if (!query) return groups;

            const seen = new Set(held.map(item => item.symbol));
            const market = [];
            for (const pair of TV_CRYPTO) {
                const matches = pair.symbol.startsWith(query) || pair.detail.toUpperCase().startsWith(query)
                    || pair.aliases.some(alias => alias.startsWith(query));
                if (!matches || seen.has(pair.symbol)) continue;
                market.push(pair);
                seen.add(pair.symbol);
            }
            const catalog = this.tvMarketTickers ?? [];
            const exact = catalog.includes(query) ? [query] : [];
            for (const symbol of [...exact, ...TV_COMMON_STOCKS, ...catalog]) {
                if (market.length >= TV_MARKET_LIMIT) break;
                if (!symbol.startsWith(query) || seen.has(symbol)) continue;
                market.push({ symbol });
                seen.add(symbol);
            }
            groups.push({ key: 'market', label: 'หุ้นและคริปโตที่แนะนำ', options: market });
            if (!seen.has(query) && TV_SYMBOL_PATTERN.test(query)) {
                groups.push({ key: 'custom', options: [{ symbol: query, custom: true }] });
            }
            return groups.filter(group => group.options.length);
        },
        tvSymbolOptions() {
            return this.tvSymbolGroups.flatMap(group => group.options);
        },
        batchEstimatedTotalUsd() {
            if (!this.batchList) return 0;
            return this.batchList.reduce((sum, item) => sum + (Number(item.price || 0) * Number(item.qty || 0)), 0);
        },
        isBatchConfirmValid() {
            return (this.batchConfirmText || '').trim().toLowerCase() === 'ok';
        }
    },
    methods: {
        onCustomSellStockSelected(item) {
            if (!item || !item.symbol || !this.holdings) return;
            const h = this.holdings.find(x => x.symbol.toUpperCase() === item.symbol.toUpperCase());
            if (h) {
                item.symbol = h.symbol;
                item.price = Number(h.last_price || 0.0);
                item.qty = Number(h.quantity || 1.0);
                item.maxQty = Number(h.quantity || 0.0);
                item.theme = h.theme || '';
                item.priceMsg = uiText("ในพอร์ต ${0}", this.formatNum(h.last_price));
                item.priceError = false;
            }
        },
        setCustomItemSide(item, side) {
            item.side = side;
            if (side === 'SELL') {
                const exists = this.holdings && this.holdings.some(h => h.symbol.toUpperCase() === (item.symbol || '').toUpperCase());
                if (!exists) {
                    if (this.holdings && this.holdings.length > 0) {
                        item.symbol = this.holdings[0].symbol;
                        this.onCustomSellStockSelected(item);
                    } else {
                        item.symbol = '';
                        item.price = 0.0;
                        item.qty = 0.0;
                        item.maxQty = 0.0;
                    }
                } else {
                    this.onCustomSellStockSelected(item);
                }
            } else {
                item.maxQty = null;
                if (item.symbol) {
                    this.fetchPriceForOrder(item);
                }
            }
        },
        async fetchPriceForOrder(item) {
            if (!item || !this.ownerAuthenticated) return;
            const sym = (item.symbol || '').trim().toUpperCase();
            item.symbol = sym;
            if (!sym) return;

            item.searchingPrice = true;
            item.priceMsg = uiText("กำลังค้นหาราคา...");
            item.priceError = false;

            try {
                const res = await fetch(`${this.getApiBase()}/api/v1/public/quote?symbol=${encodeURIComponent(sym)}`, {
                    credentials: 'same-origin',
                    headers: this.getAuthHeaders(),
                    cache: 'no-store'
                });
                if (res.status === 401) {
                    if (this.ownerAuthenticated) this.logout(true);
                    return;
                }
                const data = await res.json();
                if (data && data.status === 'success' && data.price > 0) {
                    item.price = Number(data.price);
                    item.priceMsg = `${data.currency || 'USD'} $${this.formatNum(data.price)}`;
                    item.priceError = false;
                    if (!item.qty || Number(item.qty) <= 0) {
                        item.qty = 1.0;
                    }
                } else {
                    item.priceMsg = uiText("! ไม่พบราคา {0}", sym);
                    item.priceError = true;
                }
            } catch (err) {
                console.error("fetchPriceForOrder error:", err);
                item.priceMsg = uiText("! ขัดข้อง");
                item.priceError = true;
            } finally {
                item.searchingPrice = false;
            }
        },
        addBatchRow() {
            const item = {
                symbol: "NVDA",
                side: "BUY",
                order_type: "LIMIT",
                price: 0.0,
                qty: 1.0,
                searchingPrice: false,
                priceMsg: '',
                priceError: false
            };
            this.batchList.push(item);
            this.fetchPriceForOrder(item);
        },
        removeBatchRow(idx) {
            this.batchList.splice(idx, 1);
        },
        selectSymbolForChart(sym) {
            if (!sym) return;
            this.currentTab = 'trade';
            this.tvSymbol = sym.toUpperCase();
            this.tvSymbolChosen = true;
            if (this.browserTradingViewAllowed) this.tvChartOpen = true;
            this.closeTvSymbolPicker();
            this.$nextTick(() => {
                document.getElementById('tvChartSection')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
            });
        },
        openTvSymbolPicker() {
            if (this.showSearchResults) return;
            this.showSearchResults = true;
            this.loadTvMarketTickers();
        },
        async loadTvMarketTickers() {
            if (this.tvMarketTickers || this.tvCatalogLoading) return;
            this.tvCatalogLoading = true;
            try {
                const response = await fetch('/dashboard/assets/tradingview-tickers.json', { credentials: 'omit', priority: 'low' });
                if (!response.ok) return;
                const { tickers } = await response.json();
                if (Array.isArray(tickers)) this.tvMarketTickers = Object.freeze(tickers);
            } catch {
                // Holdings and the common suggestions also work without the catalog.
            } finally {
                this.tvCatalogLoading = false;
            }
        },
        closeTvSymbolPicker() {
            this.showSearchResults = false;
            this.tvSearchQuery = '';
            this.tvFocusedSymbol = '';
        },
        toggleTvSymbolPicker() {
            if (this.showSearchResults) {
                this.closeTvSymbolPicker();
                return;
            }
            this.openTvSymbolPicker();
            this.$refs.tvSymbolInput?.focus();
        },
        blurTvSymbolPicker(event) {
            if (!event.currentTarget.contains(event.relatedTarget)) this.closeTvSymbolPicker();
        },
        updateTvSearch(event) {
            this.tvSearchQuery = event.target.value;
            this.tvFocusedSymbol = '';
            this.openTvSymbolPicker();
        },
        moveTvSymbolFocus(direction) {
            this.openTvSymbolPicker();
            const options = this.tvSymbolOptions;
            if (!options.length) return;
            const current = options.findIndex(item => item.symbol === this.tvFocusedSymbol);
            const index = current < 0 ? (direction > 0 ? 0 : options.length - 1)
                : Math.max(0, Math.min(options.length - 1, current + direction));
            this.tvFocusedSymbol = options[index].symbol;
            this.$nextTick(() => document.getElementById(`tv-option-${this.tvFocusedSymbol}`)?.scrollIntoView({ block: 'nearest' }));
        },
        submitTvSearch() {
            if (!this.showSearchResults) {
                this.openTvSymbolPicker();
                return;
            }
            const options = this.tvSymbolOptions;
            const focused = options.find(option => option.symbol === this.tvFocusedSymbol);
            const query = this.tvSearchTerm;
            if (!query && !focused) return;
            const exactHolding = this.tvHoldingSymbols.find(option => option.symbol === query);
            const alias = TV_CRYPTO.find(pair => pair.aliases.includes(query) || pair.detail.toUpperCase() === query);
            const exact = options.find(option => option.symbol === query && !option.custom);
            const option = focused ?? exactHolding ?? alias ?? exact ?? options[0];
            if (option) this.selectSymbolForChart(option.symbol);
        },
        setTvInterval(tf) {
            this.tvInterval = tf;
        },
        setTvStyle(style) {
            this.tvStyle = style;
        },
        selectThemeForBatch(theme) {
            this.selectedThemeToTrade = theme;
            this.setBatchMode('theme');
            const el = document.getElementById('batchDeskSection');
            if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        },
        setBatchMode(mode) {
            this.batchMode = mode;
            if (mode === 'custom') {
                const initialRow = {
                    symbol: "NVDA",
                    side: "BUY",
                    order_type: "LIMIT",
                    price: 0.0,
                    qty: 1.0,
                    searchingPrice: false,
                    priceMsg: '',
                    priceError: false
                };
                this.batchList = [initialRow];
                this.fetchPriceForOrder(initialRow);
            } else if (mode === 'theme') {
                if (!this.selectedThemeToTrade && this.themePerformanceList.length > 0) {
                    this.selectedThemeToTrade = this.themePerformanceList[0].theme;
                }
                this.generateThemeOrders();
            } else if (mode === 'liquidate') {
                this.generateLiquidateOrders();
            }
        },
        generateThemeOrders() {
            if (!this.selectedThemeToTrade || !this.holdings) return;
            const matching = this.holdings.filter(h => h.theme === this.selectedThemeToTrade);
            const orders = [];
            for (const h of matching) {
                let qty = h.quantity;
                if (this.themeTradeAction === 'SELL_HALF') {
                    qty = Number((h.quantity * 0.5).toFixed(4));
                }
                orders.push({
                    symbol: h.symbol,
                    side: 'SELL',
                    order_type: 'LIMIT',
                    price: h.last_price || 0.0,
                    qty: qty,
                    maxQty: h.quantity,
                    theme: h.theme
                });
            }
            this.batchList = orders;
        },
        generateLiquidateOrders() {
            if (!this.holdings) return;
            const orders = [];
            for (const h of this.holdings) {
                if (h.quantity > 0) {
                    orders.push({
                        symbol: h.symbol,
                        side: 'SELL',
                        order_type: this.liquidateOrderType,
                        price: h.last_price || 0.0,
                        qty: h.quantity,
                        maxQty: h.quantity,
                        theme: h.theme
                    });
                }
            }
            this.batchList = orders;
        },
        openBatchConfirmModal() {
            if (!this.requireActionSession()) return;
            if (!this.batchList || this.batchList.length === 0) {
                alert(uiText("ไม่มีรายการคำสั่งซื้อขายในคิว"));
                return;
            }
            this.batchConfirmText = '';
            this.batchResult = null;
            this.showBatchConfirmModal = true;
        },
        closeBatchConfirmModal() {
            this.showBatchConfirmModal = false;
            this.batchConfirmText = '';
        },
        async executeConfirmedBatchOrders() {
            if (!this.requireActionSession()) return;
            if (!this.isBatchConfirmValid) return;
            this.batchSubmitting = true;
            this.batchResult = null;
            try {
                const payload = this.batchList.map(item => ({
                    symbol: item.symbol.toUpperCase().trim(),
                    side: item.side,
                    order_type: item.order_type,
                    price: Number(item.price || 0),
                    qty: Number(item.qty || 0),
                    is_dry_run: this.isDryRun
                }));

                const res = await fetch(`${this.getApiBase()}/api/v1/trade/batch-order`, {
                    method: "POST",
                    credentials: 'same-origin',
                    headers: this.getActionHeaders(),
                    body: JSON.stringify(payload)
                });
                const data = await res.json();
                if (res.status === 401) {
                    this.handleMutation401(data?.detail);
                    return;
                }
                this.batchResult = data;
                if (data && data.results) {
                    const successCount = data.results.filter(r => r.status && r.status.includes('SUCCESS')).length;
                    const failCount = data.results.length - successCount;
                    if (data.mode === 'DRY_RUN') {
                        alert(uiText("[DRY-RUN] จำลองส่งคำสั่งสำเร็จ!\nตรวจสอบคำสั่ง: {0} รายการ\n(ระบบทำงานสมบูรณ์ 100% ปลอดภัย ไม่มีการตัดเงินหรือหุ้นจริง)", successCount));
                    } else {
                        alert(uiText("[LIVE] ผลการส่งคำสั่งไปยัง Webull:\nสำเร็จ: {0} รายการ\nไม่สำเร็จ: {1} รายการ", successCount, failCount));
                        await this.loadPortfolio();
                    }
                    this.closeBatchConfirmModal();
                } else {
                    alert(uiText("ผลการส่งคำสั่ง: {0}", JSON.stringify(data)));
                }
            } catch(err) {
                alert(uiText("เกิดข้อผิดพลาดในการส่งคำสั่ง: {0}", err.message));
            } finally {
                this.batchSubmitting = false;
            }
        }
    }
};
