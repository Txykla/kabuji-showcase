-- 1. บันทึก Token สำหรับ Stateless Cloud Run Environment
CREATE TABLE IF NOT EXISTS api_token_vault (
    id SERIAL PRIMARY KEY,
    service_name VARCHAR(50) UNIQUE NOT NULL,
    access_token TEXT NOT NULL,
    refresh_token TEXT,
    expires_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- 2. บันทึก Snapshot พอร์ตโฟลิโอสำหรับ Time-Series NAV Chart
CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id BIGSERIAL PRIMARY KEY,
    account_id VARCHAR(50) NOT NULL,
    total_market_value NUMERIC(15, 2) NOT NULL,
    total_cash_balance NUMERIC(15, 2) NOT NULL,
    total_unrealized_pnl NUMERIC(15, 2) NOT NULL,
    currency VARCHAR(10) DEFAULT 'THB',
    recorded_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- 3. บันทึก Position หุ้นรายตัว พร้อมแท็ก Theme สำหรับ Pie Chart
CREATE TABLE IF NOT EXISTS position_records (
    id BIGSERIAL PRIMARY KEY,
    snapshot_id BIGINT REFERENCES portfolio_snapshots(id) ON DELETE CASCADE,
    position_id VARCHAR(64),
    symbol VARCHAR(20) NOT NULL,
    instrument_type VARCHAR(20) DEFAULT 'EQUITY',
    currency VARCHAR(10) NOT NULL,
    quantity NUMERIC(16, 6) NOT NULL,
    cost_price NUMERIC(12, 4) NOT NULL,
    last_price NUMERIC(12, 4) NOT NULL,
    market_value NUMERIC(15, 2) NOT NULL,
    unrealized_pnl NUMERIC(15, 2) NOT NULL,
    investment_theme VARCHAR(50) DEFAULT 'General',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- 4. บันทึกประวัติคำสั่งซื้อขายจริง เพื่อนำไปพลอต Overlay บนกราฟแท่งเทียน
CREATE TABLE IF NOT EXISTS order_history (
    id BIGSERIAL PRIMARY KEY,
    account_id VARCHAR(50) NOT NULL,
    order_id VARCHAR(100) UNIQUE NOT NULL,
    symbol VARCHAR(20) NOT NULL,
    side VARCHAR(10) NOT NULL, -- BUY หรือ SELL
    order_type VARCHAR(20) NOT NULL, -- LIMIT หรือ MARKET
    price NUMERIC(12, 4),
    quantity NUMERIC(16, 6) NOT NULL,
    status VARCHAR(30) NOT NULL,
    executed_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);