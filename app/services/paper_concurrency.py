"""Concurrency & Race Condition Validation Engine for Paper Orders (Phase 3).

Provides test execution harness for validating:
- Atomic preview token consumption (with_for_update locking)
- Idempotent order submission deduplication under concurrent load
- Double-spend and cash overdraft prevention
- Multi-portfolio concurrent execution isolation
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional


@dataclass
class ConcurrencyTestResult:
    total_submissions: int
    successful_orders: int
    idempotent_hits: int
    rejected_submissions: int
    consumed_token_rejections: int
    errors: List[str]
    responses: List[Dict[str, Any]]


def run_parallel_order_submissions(
    submit_fn: Callable[[Dict[str, Any]], Dict[str, Any]],
    order_payloads: List[Dict[str, Any]],
    max_workers: int = 4,
) -> ConcurrencyTestResult:
    """Submit a batch of orders in parallel threads using the supplied submission function.

    Tracks execution outcomes, idempotent hits, rejections, and race condition failures.
    """
    total = len(order_payloads)
    successes = 0
    idempotent_hits = 0
    rejections = 0
    consumed_rejections = 0
    errors: List[str] = []
    responses: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(submit_fn, payload): payload
            for payload in order_payloads
        }

        for future in as_completed(future_map):
            try:
                res = future.result()
                responses.append(res)
                st = res.get("status")
                if st == "SUCCESS":
                    successes += 1
                elif st == "IDEMPOTENT_HIT":
                    idempotent_hits += 1
                elif st in ("REJECTED", "ERROR") or res.get("status_code", 200) >= 400:
                    rejections += 1
                    err_msg = str(res.get("detail") or res.get("message") or "")
                    if "PREVIEW_CONSUMED" in err_msg or "already been used" in err_msg:
                        consumed_rejections += 1
                else:
                    successes += 1
            except Exception as exc:
                errors.append(str(exc))
                rejections += 1

    return ConcurrencyTestResult(
        total_submissions=total,
        successful_orders=successes,
        idempotent_hits=idempotent_hits,
        rejected_submissions=rejections,
        consumed_token_rejections=consumed_rejections,
        errors=errors,
        responses=responses,
    )
