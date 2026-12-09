'use strict';

// Auto-synced standalone copy of agents/fixtures/showcase/catalog.json (zero network fetch required).
const SHOWCASE_CATALOG = {
  "schema_version": "showcase-v1.0.0",
  "generated_at_utc": "2026-11-13T18:50:00Z",
  "generated_at_et": "2026-11-13 13:50:00 America/New_York (EST)",
  "mode": "paper",
  "synthetic_label": "SIMULATED / SYNTHETIC",
  "watermark": "SYNTHETIC DEMO / FOR ILLUSTRATION ONLY",
  "simulation_assumptions": {
    "mode": "paper",
    "min_fee_usd": 0.2,
    "fee_per_share_usd": 0.005,
    "half_spread_bps": 5,
    "impact_bps_per_1000_sh": 1,
    "price_band_max_pct": 20.0,
    "timezone_display": "America/New_York / UTC"
  },
  "allowed_synthetic_tickers": [
    "SYNTH",
    "DEMO",
    "ALPHA",
    "VECTR",
    "PRISM",
    "ORBIT",
    "PULSE",
    "QUARTZ",
    "LEDGER"
  ],
  "scenarios": [
    {
      "scenario_id": "01_normal_fill",
      "order_index": 1,
      "title": "Normal Limit Fill (BUY)",
      "category_badge": "FILLED",
      "synthetic_ticker": "SYNTH",
      "portfolio": "showcase-synth-01",
      "summary_tagline": "Scheduled research run approves BUY on synthetic ticker SYNTH; paper LIMIT order fills with 5 bps half-spread + impact slippage and $0.20 minimum fee.",
      "research_run": {
        "run_id": "run-synth-001",
        "idempotency_key": "idem-run-synth-001",
        "portfolio": "showcase-synth-01",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-10T14:35:00Z",
        "scheduled_at_et": "2026-11-10 09:35:00 America/New_York (EST)",
        "started_at_utc": "2026-11-10T14:35:01.000000Z",
        "finished_at_utc": "2026-11-10T14:35:08.500000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 3,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Regular US equity session OPEN; fresh synthetic quote ingested; emitted BUY thesis for SYNTH.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-synth-001",
        "idempotency_key": "idem-dec-synth-001",
        "run_id": "run-synth-001",
        "portfolio": "showcase-synth-01",
        "action": "BUY",
        "display_action_label": "BUY",
        "ticker": "SYNTH",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-10T14:34:50.000000Z",
        "market_ts_utc": "2026-11-10T14:34:58.000000Z",
        "observed_ts_utc": "2026-11-10T14:35:01.000000Z",
        "thesis": "Synthetic momentum score cleared +0.72 rule threshold on SYNTH at reference $100.00 with crisp quote freshness (3s age). Proposing 10 shares LIMIT BUY at $101.00.",
        "source_urls": [
          "https://example.invalid/research/synth-momentum-brief"
        ],
        "order_ref": "ord-synth-001"
      },
      "paper_order": {
        "present": true,
        "client_order_id": "ord-synth-001",
        "mode": "paper",
        "symbol": "SYNTH",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": 10.0,
        "limit_price": 101.0,
        "market_price": 100.0,
        "filled_qty": 10.0,
        "avg_fill_price": 100.0501,
        "slippage_points": 0.0501,
        "fee_usd": 0.2,
        "status": "FILLED",
        "rejection_reason": null,
        "execution_records": [
          {
            "seq": 1,
            "qty": 10.0,
            "price": 100.0501,
            "fee": 0.2,
            "executed_at": "2026-11-10T14:35:09.000000Z",
            "exec_time_ns": 1794321309000000000
          }
        ],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 8999.3,
        "cash_delta_usd": -1000.7,
        "positions": [
          {
            "symbol": "SYNTH",
            "quantity": 10.0,
            "avg_cost": 100.07,
            "last_price": 100.0501,
            "market_value": 1000.5
          }
        ],
        "market_value_usd": 1000.5,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 9999.8,
        "unrealized_pnl_usd": -0.2,
        "provenance_source": "SERVER_PERSISTED_EXECUTION_RECORDS",
        "provenance_reason": "Single fill tranche verified from server execution_records (fee $0.20).",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: 1/1 scheduled run succeeded; SYNTH BUY limit filled cleanly.",
        "status_tag": "BALANCED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 1,
          "rejected_orders": 0,
          "nav_usd": 9999.8,
          "cash_usd": 8999.3
        },
        "alerts": [],
        "evidence_links": [
          "run:run-synth-001",
          "decision:dec-synth-001",
          "order:ord-synth-001#seq=1"
        ],
        "unsupported_capabilities_note": "Live broker routing, real market data feeds, and multi-user authentication are not active in this Phase 4 static demo."
      }
    },
    {
      "scenario_id": "02_no_action_hold",
      "order_index": 2,
      "title": "Disciplined No-Action Decision (NO_ACTION)",
      "category_badge": "NO_ACTION",
      "synthetic_ticker": "DEMO",
      "portfolio": "showcase-synth-02",
      "summary_tagline": "Agent evaluates DEMO cleanly, records NO_ACTION in the schema (UI label: Pass), and avoids unnecessary turnover.",
      "research_run": {
        "run_id": "run-demo-002",
        "idempotency_key": "idem-run-demo-002",
        "portfolio": "showcase-synth-02",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-10T15:00:00Z",
        "scheduled_at_et": "2026-11-10 10:00:00 America/New_York (EST)",
        "started_at_utc": "2026-11-10T15:00:01.000000Z",
        "finished_at_utc": "2026-11-10T15:00:06.000000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 4,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Evaluated synthetic candidate DEMO; reward-to-risk ratio below minimum gate; recorded NO_ACTION.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-demo-002",
        "idempotency_key": "idem-dec-demo-002",
        "run_id": "run-demo-002",
        "portfolio": "showcase-synth-02",
        "action": "NO_ACTION",
        "display_action_label": "Pass (schema: NO_ACTION)",
        "ticker": "DEMO",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-10T14:59:50.000000Z",
        "market_ts_utc": "2026-11-10T14:59:57.000000Z",
        "observed_ts_utc": "2026-11-10T15:00:01.000000Z",
        "thesis": "DEMO expected spread-adjusted edge (+0.4%) fell below rule-2026.11.1 hurdle (+1.5%). Recording schema action NO_ACTION to preserve capital and avoid fee drag.",
        "source_urls": [
          "https://example.invalid/research/demo-neutral-screen"
        ],
        "order_ref": null
      },
      "paper_order": {
        "present": false,
        "client_order_id": null,
        "mode": "paper",
        "symbol": "DEMO",
        "side": null,
        "order_type": null,
        "quantity": 0.0,
        "limit_price": null,
        "market_price": 75.0,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "NONE",
        "rejection_reason": "No paper order submitted because decision action was NO_ACTION.",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 10000.0,
        "cash_delta_usd": 0.0,
        "positions": [],
        "market_value_usd": 0.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "NO_EXECUTION_REQUIRED",
        "provenance_reason": "No fill occurred; cash and NAV remained conserved at $10,000.00.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: Run succeeded with disciplined NO_ACTION on DEMO; $0 fees incurred.",
        "status_tag": "NO_ACTION",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 0,
          "nav_usd": 10000.0,
          "cash_usd": 10000.0
        },
        "alerts": [],
        "evidence_links": [
          "run:run-demo-002",
          "decision:dec-demo-002"
        ],
        "unsupported_capabilities_note": "Live broker routing and external market screening feeds are disabled in this standalone showcase."
      }
    },
    {
      "scenario_id": "03_stale_closed_session",
      "order_index": 3,
      "title": "Market Closure & Stale Quote Guard (CLOSED)",
      "category_badge": "CLOSED / STALE",
      "synthetic_ticker": "ALPHA",
      "portfolio": "showcase-synth-03",
      "summary_tagline": "Weekend/holiday calendar closure flags ALPHA quote as 64,801s stale; run skips execution cleanly and preserves existing holdings.",
      "research_run": {
        "run_id": "run-alpha-003",
        "idempotency_key": "idem-run-alpha-003",
        "portfolio": "showcase-synth-03",
        "outcome": "SKIPPED",
        "journal_status": "skipped",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-14T15:00:00Z",
        "scheduled_at_et": "2026-11-14 10:00:00 America/New_York (EST)",
        "started_at_utc": "2026-11-14T15:00:01.000000Z",
        "finished_at_utc": "2026-11-14T15:00:02.000000Z",
        "market_session": "CLOSED",
        "is_stale": true,
        "quote_age_seconds": 64801,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "US market calendar reports CLOSED (weekend/holiday). Latest synthetic ALPHA quote age is 64,801s (stale); execution suppressed.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-alpha-003",
        "idempotency_key": "idem-dec-alpha-003",
        "run_id": "run-alpha-003",
        "portfolio": "showcase-synth-03",
        "action": "HOLD",
        "display_action_label": "HOLD (Stale/Closed)",
        "ticker": "ALPHA",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-13T21:00:00.000000Z",
        "market_ts_utc": "2026-11-13T21:00:00.000000Z",
        "observed_ts_utc": "2026-11-14T15:00:01.000000Z",
        "thesis": "Prior position in ALPHA (10 shares @ $50.00) held untouched because market session is CLOSED and synthetic quote age exceeds 300s freshness bound.",
        "source_urls": [
          "https://example.invalid/calendar/synthetic-us-session-closed"
        ],
        "order_ref": null
      },
      "paper_order": {
        "present": false,
        "client_order_id": null,
        "mode": "paper",
        "symbol": "ALPHA",
        "side": null,
        "order_type": null,
        "quantity": 0.0,
        "limit_price": null,
        "market_price": 50.0,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "NONE",
        "rejection_reason": "Session CLOSED and quote stale (64,801s old); no order submitted.",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 9500.0,
        "cash_after_usd": 9500.0,
        "cash_delta_usd": 0.0,
        "positions": [
          {
            "symbol": "ALPHA",
            "quantity": 10.0,
            "avg_cost": 50.0,
            "last_price": 50.0,
            "market_value": 500.0
          }
        ],
        "market_value_usd": 500.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "NO_EXECUTION_REQUIRED",
        "provenance_reason": "Market CLOSED; existing ALPHA position and $9,500.00 cash stayed unchanged.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: Session CLOSED & ALPHA quote stale (64,801s); HOLD maintained.",
        "status_tag": "CLOSED_STALE",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 0,
          "nav_usd": 10000.0,
          "cash_usd": 9500.0
        },
        "alerts": [
          "STALE_QUOTE: ALPHA market_ts is 64,801s behind observed_ts (session CLOSED)."
        ],
        "evidence_links": [
          "run:run-alpha-003",
          "decision:dec-alpha-003"
        ],
        "unsupported_capabilities_note": "Full exchange holiday overrides and DST calendar synchronization are documented V-01 prerequisites, not active live feeds."
      }
    },
    {
      "scenario_id": "04_missed_run",
      "order_index": 4,
      "title": "Expected Run Unobserved (MISSED)",
      "category_badge": "MISSED RUN",
      "synthetic_ticker": "VECTR",
      "portfolio": "showcase-synth-04",
      "summary_tagline": "Market calendar expected a 09:35 EST research run for VECTR, but cron never fired; briefing flags MISSED distinctly from CLOSED/stale.",
      "research_run": {
        "run_id": null,
        "idempotency_key": null,
        "portfolio": "showcase-synth-04",
        "outcome": "MISSED",
        "journal_status": null,
        "journal_record_written": false,
        "expected_by_calendar": true,
        "observed": false,
        "scheduled_at_utc": "2026-11-11T14:35:00Z",
        "scheduled_at_et": "2026-11-11 09:35:00 America/New_York (EST)",
        "started_at_utc": null,
        "finished_at_utc": null,
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": null,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Expected scheduled run slot (09:35 EST, market OPEN) produced zero observed research_runs DB row. Denominator accounting logs MISSED rather than fabricating a run.",
        "error_code": "SCHEDULED_RUN_MISSED",
        "error_summary": "Expected run at 2026-11-11T14:35:00Z was not observed by the monitoring window."
      },
      "decision_journal": {
        "present": false,
        "decision_id": null,
        "idempotency_key": null,
        "run_id": null,
        "portfolio": "showcase-synth-04",
        "action": null,
        "display_action_label": "NONE (MISSED RUN)",
        "ticker": "VECTR",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": null,
        "market_ts_utc": null,
        "observed_ts_utc": null,
        "thesis": "No decision written because the scheduled research run was never observed (outcome=MISSED). Distinct from NO_ACTION and distinct from market CLOSED.",
        "source_urls": [],
        "order_ref": null
      },
      "paper_order": {
        "present": false,
        "client_order_id": null,
        "mode": "paper",
        "symbol": "VECTR",
        "side": null,
        "order_type": null,
        "quantity": 0.0,
        "limit_price": null,
        "market_price": null,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "NONE",
        "rejection_reason": "Run was MISSED (unobserved); zero orders generated.",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 10000.0,
        "cash_delta_usd": 0.0,
        "positions": [],
        "market_value_usd": 0.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "NO_EXECUTION_REQUIRED",
        "provenance_reason": "Zero executions; missed run surfaced transparently in scheduler denominator without ledger drift.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing ALERT: 1 expected VECTR run MISSED (observed_runs=0 / expected_runs=1).",
        "status_tag": "MISSED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 0,
          "missed_runs": 1,
          "filled_orders": 0,
          "rejected_orders": 0,
          "nav_usd": 10000.0,
          "cash_usd": 10000.0
        },
        "alerts": [
          "MISSED_SCHEDULED_RUN: Slot 2026-11-11 09:35 EST expected=1, observed=0 for VECTR watchdog."
        ],
        "evidence_links": [
          "calendar-slot:2026-11-11T14:35:00Z#status=MISSED"
        ],
        "unsupported_capabilities_note": "Durable queue/worker retries for missed runs belong to Phase 5 (5.3) and are not claimed as live infrastructure here."
      }
    },
    {
      "scenario_id": "05_structured_error",
      "order_index": 5,
      "title": "Structured Ingestion Error Path",
      "category_badge": "ERROR PATH",
      "synthetic_ticker": "PRISM",
      "portfolio": "showcase-synth-05",
      "summary_tagline": "Quote snapshot request times out cleanly with structured error_code and fail-closed halt of order creation\u2014zero UI crash or silent fallback.",
      "research_run": {
        "run_id": "run-prism-005",
        "idempotency_key": "idem-run-prism-005",
        "portfolio": "showcase-synth-05",
        "outcome": "FAILED",
        "journal_status": "failed",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-12T14:35:00Z",
        "scheduled_at_et": "2026-11-12 09:35:00 America/New_York (EST)",
        "started_at_utc": "2026-11-12T14:35:01.000000Z",
        "finished_at_utc": "2026-11-12T14:35:06.100000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": null,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Ingestion aborted fail-closed after synthetic quote feed timeout on PRISM.",
        "error_code": "QUOTE_FEED_TIMEOUT",
        "error_summary": "SYNTHETIC_QUOTE_TIMEOUT: Simulated market quote snapshot timed out after 5000ms (no silent fallback to cached price)."
      },
      "decision_journal": {
        "present": false,
        "decision_id": null,
        "idempotency_key": null,
        "run_id": "run-prism-005",
        "portfolio": "showcase-synth-05",
        "action": null,
        "display_action_label": "ABORTED (ERROR)",
        "ticker": "PRISM",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": null,
        "market_ts_utc": null,
        "observed_ts_utc": "2026-11-12T14:35:06.100000Z",
        "thesis": "No trade thesis persisted because run failed during data ingestion (error_code=QUOTE_FEED_TIMEOUT). Error details are escaped safely as plain text.",
        "source_urls": [],
        "order_ref": null
      },
      "paper_order": {
        "present": false,
        "client_order_id": null,
        "mode": "paper",
        "symbol": "PRISM",
        "side": null,
        "order_type": null,
        "quantity": 0.0,
        "limit_price": null,
        "market_price": null,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "NONE",
        "rejection_reason": "Blocked fail-closed: upstream run ended with status=failed (QUOTE_FEED_TIMEOUT).",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 10000.0,
        "cash_delta_usd": 0.0,
        "positions": [],
        "market_value_usd": 0.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "NO_EXECUTION_REQUIRED",
        "provenance_reason": "Failed ingestion wrote zero fills; cash and NAV remained exact at $10,000.00.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing ERROR: PRISM run failed safely (QUOTE_FEED_TIMEOUT); ledger untouched.",
        "status_tag": "FAILED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 0,
          "nav_usd": 10000.0,
          "cash_usd": 10000.0
        },
        "alerts": [
          "RUN_FAILED [QUOTE_FEED_TIMEOUT]: PRISM run terminated fail-closed after 5000ms timeout."
        ],
        "evidence_links": [
          "run:run-prism-005#status=failed"
        ],
        "unsupported_capabilities_note": "Live retry queues and alerting webhooks are not active inside this static synthetic demo."
      }
    },
    {
      "scenario_id": "06_price_band_rejected",
      "order_index": 6,
      "title": "Out-of-Market Price Band Rejection (>20%)",
      "category_badge": "REJECTED >20%",
      "synthetic_ticker": "ORBIT",
      "portfolio": "showcase-synth-06",
      "summary_tagline": "Limit price $65.00 deviates +30.0% above $50.00 synthetic market price; risk engine blocks fat-finger order before ledger debit.",
      "research_run": {
        "run_id": "run-orbit-006",
        "idempotency_key": "idem-run-orbit-006",
        "portfolio": "showcase-synth-06",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-12T15:00:00Z",
        "scheduled_at_et": "2026-11-12 10:00:00 America/New_York (EST)",
        "started_at_utc": "2026-11-12T15:00:01.000000Z",
        "finished_at_utc": "2026-11-12T15:00:04.000000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 2,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Proposed BUY order on ORBIT; downstream fill engine rejected due to +30.0% price-band violation.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-orbit-006",
        "idempotency_key": "idem-dec-orbit-006",
        "run_id": "run-orbit-006",
        "portfolio": "showcase-synth-06",
        "action": "BUY",
        "display_action_label": "BUY (Rejected at Risk Band)",
        "ticker": "ORBIT",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-12T14:59:55.000000Z",
        "market_ts_utc": "2026-11-12T14:59:59.000000Z",
        "observed_ts_utc": "2026-11-12T15:00:01.000000Z",
        "thesis": "Extreme limit test: decision requested 10 shares ORBIT with synthetic fat-finger limit $65.00 vs $50.00 market price to demonstrate 20% band enforcement.",
        "source_urls": [
          "https://example.invalid/risk/price-band-limit-spec"
        ],
        "order_ref": "ord-orbit-006"
      },
      "paper_order": {
        "present": true,
        "client_order_id": "ord-orbit-006",
        "mode": "paper",
        "symbol": "ORBIT",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": 10.0,
        "limit_price": 65.0,
        "market_price": 50.0,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "REJECTED",
        "rejection_reason": "Limit price $65.00 deviates by 30.0% from market price $50.00, exceeding maximum allowable band of 20.0%",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 10000.0,
        "cash_delta_usd": 0.0,
        "positions": [],
        "market_value_usd": 0.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "REJECTED_PRE_EXECUTION",
        "provenance_reason": "Order rejected by 20% price band check before any sub-ledger debit.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: ORBIT order REJECTED by >20% fat-finger price band guard.",
        "status_tag": "REJECTED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 1,
          "nav_usd": 10000.0,
          "cash_usd": 10000.0
        },
        "alerts": [
          "PRICE_BAND_REJECTED: ORBIT limit $65.00 deviated 30.0% from market $50.00."
        ],
        "evidence_links": [
          "run:run-orbit-006",
          "decision:dec-orbit-006",
          "order:ord-orbit-006#REJECTED"
        ],
        "unsupported_capabilities_note": "Band thresholds here mirror synthetic paper defaults; exchange-specific LULD bands are out of scope."
      }
    },
    {
      "scenario_id": "07_partial_to_filled_tranches",
      "order_index": 7,
      "title": "Multi-Tranche Partial Fill (PARTIAL -> FILLED)",
      "category_badge": "PARTIAL -> FILLED",
      "synthetic_ticker": "PULSE",
      "portfolio": "showcase-synth-07",
      "summary_tagline": "100-share BUY executes across 2 server tranches (40 @ $40.00 + 60 @ $40.20), proving weighted-average $40.1200 price and exact fee conservation.",
      "research_run": {
        "run_id": "run-pulse-007",
        "idempotency_key": "idem-run-pulse-007",
        "portfolio": "showcase-synth-07",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-12T15:00:00Z",
        "scheduled_at_et": "2026-11-12 10:00:00 America/New_York (EST)",
        "started_at_utc": "2026-11-12T15:00:01.000000Z",
        "finished_at_utc": "2026-11-12T15:00:05.000000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 3,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Approved 100-share BUY LIMIT on PULSE; simulated partial execution followed by completion tranche.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-pulse-007",
        "idempotency_key": "idem-dec-pulse-007",
        "run_id": "run-pulse-007",
        "portfolio": "showcase-synth-07",
        "action": "BUY",
        "display_action_label": "BUY (2-Tranche Fill)",
        "ticker": "PULSE",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-12T14:59:52.000000Z",
        "market_ts_utc": "2026-11-12T14:59:58.000000Z",
        "observed_ts_utc": "2026-11-12T15:00:01.000000Z",
        "thesis": "Simulated liquidity depth splits 100 shares PULSE BUY ($40.50 limit) into 40% initial partial fill and 60% completion tranche.",
        "source_urls": [
          "https://example.invalid/research/pulse-liquidity-split"
        ],
        "order_ref": "ord-pulse-007"
      },
      "paper_order": {
        "present": true,
        "client_order_id": "ord-pulse-007",
        "mode": "paper",
        "symbol": "PULSE",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": 100.0,
        "limit_price": 40.5,
        "market_price": 40.0,
        "filled_qty": 100.0,
        "avg_fill_price": 40.12,
        "slippage_points": 0.12,
        "fee_usd": 0.5,
        "status": "FILLED",
        "rejection_reason": null,
        "execution_records": [
          {
            "seq": 1,
            "qty": 40.0,
            "price": 40.0,
            "fee": 0.2,
            "executed_at": "2026-11-12T15:01:00.000000Z",
            "exec_time_ns": 1794495660000000000
          },
          {
            "seq": 2,
            "qty": 60.0,
            "price": 40.2,
            "fee": 0.3,
            "executed_at": "2026-11-12T15:02:15.000000Z",
            "exec_time_ns": 1794495735000000000
          }
        ],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 5987.5,
        "cash_delta_usd": -4012.5,
        "positions": [
          {
            "symbol": "PULSE",
            "quantity": 100.0,
            "avg_cost": 40.125,
            "last_price": 40.2,
            "market_value": 4020.0
          }
        ],
        "market_value_usd": 4020.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10007.5,
        "unrealized_pnl_usd": 7.5,
        "provenance_source": "SERVER_PERSISTED_EXECUTION_RECORDS",
        "provenance_reason": "Two immutable execution_records tranches sum to 100 shares, weighted fill $40.1200, fees $0.50 ($0.20 + $0.30); transient cumulative_fee stays non-persisted.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: PULSE PARTIAL->FILLED across 2 tranches; NAV $10,007.50 balanced.",
        "status_tag": "BALANCED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 1,
          "rejected_orders": 0,
          "nav_usd": 10007.5,
          "cash_usd": 5987.5
        },
        "alerts": [],
        "evidence_links": [
          "run:run-pulse-007",
          "decision:dec-pulse-007",
          "order:ord-pulse-007#tranches=2"
        ],
        "unsupported_capabilities_note": "Exchange order-book queue priority is simulated synthetically rather than connected to a real venue."
      }
    },
    {
      "scenario_id": "08_cash_overdraft_prevented",
      "order_index": 8,
      "title": "Cash Overdraft Guard Prevention",
      "category_badge": "OVERDRAFT GUARD",
      "synthetic_ticker": "QUARTZ",
      "portfolio": "showcase-synth-08",
      "summary_tagline": "Sub-ledger cash is $1,000.00 while BUY QUARTZ requires $1,080.20 ($1,080.00 + $0.20 fee); overdraft guard rejects cleanly with cash >= $0.",
      "research_run": {
        "run_id": "run-quartz-008",
        "idempotency_key": "idem-run-quartz-008",
        "portfolio": "showcase-synth-08",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-12T15:30:00Z",
        "scheduled_at_et": "2026-11-12 10:30:00 America/New_York (EST)",
        "started_at_utc": "2026-11-12T15:30:01.000000Z",
        "finished_at_utc": "2026-11-12T15:30:04.000000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 3,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Competing signal proposed BUY QUARTZ exceeding remaining $1,000.00 cash buffer; rejected atomically by overdraft guard.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-quartz-008",
        "idempotency_key": "idem-dec-quartz-008",
        "run_id": "run-quartz-008",
        "portfolio": "showcase-synth-08",
        "action": "BUY",
        "display_action_label": "BUY (Blocked: Overdraft)",
        "ticker": "QUARTZ",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-12T15:29:50.000000Z",
        "market_ts_utc": "2026-11-12T15:29:58.000000Z",
        "observed_ts_utc": "2026-11-12T15:30:01.000000Z",
        "thesis": "Requested 12 shares QUARTZ @ $90.00 ($1,080.20 total debit including $0.20 fee) when $9,000.00 is already allocated to SYNTH and only $1,000.00 cash remains.",
        "source_urls": [
          "https://example.invalid/risk/cash-conservation-invariant"
        ],
        "order_ref": "ord-quartz-008"
      },
      "paper_order": {
        "present": true,
        "client_order_id": "ord-quartz-008",
        "mode": "paper",
        "symbol": "QUARTZ",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": 12.0,
        "limit_price": 90.0,
        "market_price": 90.0,
        "filled_qty": 0.0,
        "avg_fill_price": null,
        "slippage_points": null,
        "fee_usd": 0.0,
        "status": "REJECTED",
        "rejection_reason": "Insufficient cash: available $1000.00 is less than required $1080.20 ($1080.00 + $0.20 fee)",
        "execution_records": [],
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 1000.0,
        "cash_after_usd": 1000.0,
        "cash_delta_usd": 0.0,
        "positions": [
          {
            "symbol": "SYNTH",
            "quantity": 90.0,
            "avg_cost": 100.0,
            "last_price": 100.0,
            "market_value": 9000.0
          }
        ],
        "market_value_usd": 9000.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 10000.0,
        "unrealized_pnl_usd": 0.0,
        "provenance_source": "REJECTED_PRE_EXECUTION",
        "provenance_reason": "Sub-ledger cash invariant (cash >= 0) prevented overdraft; cash stayed $1,000.00.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": true
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing: QUARTZ overdraft blocked; non-negative cash invariant preserved.",
        "status_tag": "OVERDRAFT_PREVENTED",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 1,
          "nav_usd": 10000.0,
          "cash_usd": 1000.0
        },
        "alerts": [
          "CASH_OVERDRAFT_PREVENTED: QUARTZ needed $1,080.20 vs $1,000.00 available."
        ],
        "evidence_links": [
          "run:run-quartz-008",
          "decision:dec-quartz-008",
          "order:ord-quartz-008#REJECTED"
        ],
        "unsupported_capabilities_note": "Margin borrowing and short selling are explicitly unsupported in Phase 4 paper showcase mode."
      }
    },
    {
      "scenario_id": "09_unverifiable_legacy_fee",
      "order_index": 9,
      "title": "Unverifiable Legacy Fee Audit (Fail-Closed)",
      "category_badge": "FAIL-CLOSED",
      "synthetic_ticker": "LEDGER",
      "portfolio": "showcase-synth-09",
      "summary_tagline": "Legacy order lacks server execution_records while client snapshot injects bogus $50 fee; audit ignores client snapshot and fails closed (balanced=false).",
      "research_run": {
        "run_id": "run-ledger-009",
        "idempotency_key": "idem-run-ledger-009",
        "portfolio": "showcase-synth-09",
        "outcome": "SUCCEEDED",
        "journal_status": "succeeded",
        "journal_record_written": true,
        "expected_by_calendar": true,
        "observed": true,
        "scheduled_at_utc": "2026-11-12T16:00:00Z",
        "scheduled_at_et": "2026-11-12 11:00:00 America/New_York (EST)",
        "started_at_utc": "2026-11-12T16:00:01.000000Z",
        "finished_at_utc": "2026-11-12T16:00:04.000000Z",
        "market_session": "OPEN",
        "is_stale": false,
        "quote_age_seconds": 3,
        "strategy_version": "alpha-synth-v1.4",
        "rule_version": "rule-2026.11.1",
        "summary": "Historical replay audit inspected legacy LEDGER fill with missing execution_records and untrusted client snapshot fee claim.",
        "error_code": null,
        "error_summary": null
      },
      "decision_journal": {
        "present": true,
        "decision_id": "dec-ledger-009",
        "idempotency_key": "idem-dec-ledger-009",
        "run_id": "run-ledger-009",
        "portfolio": "showcase-synth-09",
        "action": "HOLD",
        "display_action_label": "HOLD (Audit Blocked)",
        "ticker": "LEDGER",
        "rule_version": "rule-2026.11.1",
        "source_ts_utc": "2026-11-12T15:59:50.000000Z",
        "market_ts_utc": "2026-11-12T15:59:58.000000Z",
        "observed_ts_utc": "2026-11-12T16:00:01.000000Z",
        "thesis": "Replay audit quarantined historical LEDGER order: execution_records=null and transient cumulative_fee=None (not a DB column). Client-writable snapshot claim ($50.00 fee) disregarded.",
        "source_urls": [
          "https://example.invalid/audit/fail-closed-fee-provenance"
        ],
        "order_ref": "ord-ledger-009"
      },
      "paper_order": {
        "present": true,
        "client_order_id": "ord-ledger-009",
        "mode": "paper",
        "symbol": "LEDGER",
        "side": "BUY",
        "order_type": "LIMIT",
        "quantity": 10.0,
        "limit_price": 100.0,
        "market_price": 100.0,
        "filled_qty": 10.0,
        "avg_fill_price": 100.0,
        "slippage_points": 0.0,
        "fee_usd": 0.0,
        "status": "UNVERIFIABLE_LEGACY_FEE",
        "rejection_reason": "MISSING_SERVER_EVIDENCE: execution_records is null; client-writable snapshot fee ($50.00) cannot certify reconciliation; further fills blocked (HTTP 400 UNVERIFIABLE_LEGACY_FEE).",
        "execution_records": null,
        "transient_cumulative_fee_attr": null,
        "cumulative_fee_db_column": false
      },
      "subledger_audit": {
        "cash_before_usd": 10000.0,
        "cash_after_usd": 8999.6,
        "cash_delta_usd": -1000.4,
        "positions": [
          {
            "symbol": "LEDGER",
            "quantity": 10.0,
            "avg_cost": 100.04,
            "last_price": 100.0,
            "market_value": 1000.0
          }
        ],
        "market_value_usd": 1000.0,
        "nav_before_usd": 10000.0,
        "nav_after_usd": 9999.6,
        "unrealized_pnl_usd": -0.4,
        "provenance_source": "MISSING_SERVER_EVIDENCE",
        "provenance_reason": "Fail closed: execution_records missing and cumulative_fee is transient Python state only (not a DB column). Discrepancy surfaced openly as balanced=false.",
        "client_snapshot_ignored": true,
        "reconcile_balanced": false
      },
      "daily_briefing": {
        "headline": "SIMULATED Briefing AUDIT ALERT: Legacy LEDGER order fail-closed (UNVERIFIABLE_LEGACY_FEE, balanced=false).",
        "status_tag": "UNVERIFIABLE_LEGACY_FEE",
        "kpis": {
          "expected_runs": 1,
          "observed_runs": 1,
          "missed_runs": 0,
          "filled_orders": 0,
          "rejected_orders": 1,
          "nav_usd": 9999.6,
          "cash_usd": 8999.6
        },
        "alerts": [
          "UNVERIFIABLE_LEGACY_FEE: ord-ledger-009 lacks server-persisted execution_records; manual ledger review required before further fills."
        ],
        "evidence_links": [
          "run:run-ledger-009",
          "decision:dec-ledger-009",
          "order:ord-ledger-009#UNVERIFIABLE_LEGACY_FEE"
        ],
        "unsupported_capabilities_note": "Automatic guessing or backfilling of missing legacy fees from client snapshots is permanently disabled."
      }
    }
  ]
};

const SHOWCASE_STORY_STEPS = [
  {
    "step_number": 1,
    "duration_label": "0:00 - 0:20",
    "step_label": "Step 1 \u00b7 Scheduled Research Run",
    "title": "Check US Market Calendar & Quote Freshness Before Any Signal",
    "scenario_id": "03_stale_closed_session",
    "synthetic_tag": "SIMULATED / SYNTHETIC",
    "summary": "Every cycle starts with an explicit calendar and freshness check. When the market is CLOSED or a synthetic quote is stale (64,801s old), execution is halted cleanly\u2014unlike real outages, missed slots are logged explicitly as MISSED.",
    "highlight_fields": [
      "market_session: CLOSED",
      "is_stale: true",
      "outcome: MISSED supported"
    ]
  },
  {
    "step_number": 2,
    "duration_label": "0:20 - 0:40",
    "step_label": "Step 2 \u00b7 Decision Journal",
    "title": "Persist Typed Thesis & NO_ACTION Discipline",
    "scenario_id": "02_no_action_hold",
    "synthetic_tag": "SIMULATED / SYNTHETIC",
    "summary": "Signals write immutable, idempotent Decision Journal records with valid schema actions (BUY, SELL, HOLD, NO_ACTION). When expected edge falls below rule hurdles, MetaMuse records NO_ACTION ('Pass' in UI) instead of forcing a trade.",
    "highlight_fields": [
      "action: NO_ACTION",
      "display: Pass",
      "source_urls: https-only"
    ]
  },
  {
    "step_number": 3,
    "duration_label": "0:40 - 1:05",
    "step_label": "Step 3 \u00b7 Paper Fill & Multi-Tranche Engine",
    "scenario_id": "07_partial_to_filled_tranches",
    "synthetic_tag": "SIMULATED / SYNTHETIC",
    "summary": "Eligible BUY/SELL orders enter the Phase 3 Paper Fill Engine (mode=paper only): enforcing 20% price bands, spread/slippage models, $0.20 min fee ($0.005/sh), overdraft checks, and multi-tranche PARTIAL->FILLED weighted averages.",
    "highlight_fields": [
      "tranches: 40 @ $40.00 + 60 @ $40.20",
      "weighted_avg: $40.1200",
      "20% price band"
    ]
  },
  {
    "step_number": 4,
    "duration_label": "1:05 - 1:25",
    "step_label": "Step 4 \u00b7 Sub-Ledger Conservation & Legacy Provenance",
    "scenario_id": "09_unverifiable_legacy_fee",
    "synthetic_tag": "SIMULATED / SYNTHETIC",
    "summary": "Replay verification reads ONLY server-written execution_records (transient cumulative_fee=None is never portrayed as a persisted DB column). Legacy orders lacking server proof fail closed as UNVERIFIABLE_LEGACY_FEE with balanced=false.",
    "highlight_fields": [
      "execution_records = proof",
      "cumulative_fee != DB col",
      "fail-closed: balanced=false"
    ]
  },
  {
    "step_number": 5,
    "duration_label": "1:25 - 1:45",
    "step_label": "Step 5 \u00b7 Zero-Hallucination Daily Briefing",
    "scenario_id": "01_normal_fill",
    "synthetic_tag": "SIMULATED / SYNTHETIC",
    "summary": "The Daily Briefing synthesizes strictly DB-derived KPIs (expected vs observed vs missed runs, cash, NAV, fills/rejections) linked to verifiable entity IDs\u2014zero hallucinated fills and zero live broker calls.",
    "highlight_fields": [
      "DB-derived KPIs",
      "entity evidence links",
      "0 private API calls"
    ]
  }
];

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { SHOWCASE_CATALOG, SHOWCASE_STORY_STEPS };
}
if (typeof window !== 'undefined') {
  window.SHOWCASE_CATALOG = SHOWCASE_CATALOG;
  window.SHOWCASE_STORY_STEPS = SHOWCASE_STORY_STEPS;
}
