const dashboardLiveOrders = {
    data() {
        return { agentLiveOrders: [], liveOrdersPhase: 'idle', liveOrdersSerial: 0 };
    },
    methods: {
        clearAgentLiveOrders() {
            this.liveOrdersSerial++;
            this.agentLiveOrders = [];
            this.liveOrdersPhase = 'idle';
        },
        async loadAgentLiveOrders() {
            if (this.isPlayground || !this.ownerAuthenticated || this.authRole !== 'HUMAN') return;
            const serial = ++this.liveOrdersSerial;
            const sessionId = this.ownerSessionId;
            const isCurrent = () => serial === this.liveOrdersSerial && sessionId === this.ownerSessionId &&
                this.ownerAuthenticated && this.authRole === 'HUMAN';
            this.liveOrdersPhase = 'loading';
            try {
                const response = await fetch(`${this.getApiBase()}/api/v1/public/ai-live-orders`, {
                    credentials: 'same-origin',
                    cache: 'no-store',
                    headers: { Accept: 'application/json' },
                    signal: globalThis.AbortSignal?.timeout?.(15000),
                });
                if (!isCurrent()) return;
                if (response.status === 401) { this.logout(true); return; }
                if (response.status === 403) this.agentLiveOrders = [];
                if (!response.ok) throw new Error('Live history unavailable');
                const data = await response.json();
                if (!isCurrent()) return;
                if (data.status !== 'success' || !Array.isArray(data.orders)) throw new Error('Invalid live history');
                this.agentLiveOrders = data.orders;
                this.liveOrdersPhase = 'ready';
            } catch (_) {
                if (isCurrent()) this.liveOrdersPhase = this.agentLiveOrders.length ? 'stale' : 'error';
            }
        },
        liveOrderOrigin(origin) {
            const labels = {
                owner_approved_agent: 'AI เสนอ · เจ้าของยืนยัน',
                muse_agent: 'คำสั่งจาก Muse',
                owner: 'คำสั่งจากเจ้าของ',
            };
            return this.t(labels[origin] || 'ยังยืนยันแหล่งที่มาไม่ได้');
        },
        liveOrderStatus(status) {
            const labels = {
                SUBMITTED: 'ส่งแล้ว · รอจับคู่',
                PARTIAL: 'จับคู่บางส่วน',
                PARTIAL_FILLED: 'จับคู่บางส่วน',
                FILLED: 'จับคู่ครบ',
                CANCELLED: 'คำสั่งถูกยกเลิก',
                REJECTED: 'ถูกปฏิเสธ',
                PENDING: 'รอยืนยันสถานะ',
            };
            return this.t(labels[status] || 'ยังไม่ทราบสถานะ');
        },
        liveOrderQuantity(value) {
            return new Intl.NumberFormat(this.displayLocale, { maximumFractionDigits: 6 }).format(value);
        },
    },
};
