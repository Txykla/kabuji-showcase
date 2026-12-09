"""Use the same snapshot valuation to derive every dashboard FX conversion."""
import math


def snapshot_fx(snapshot, positions):
    usd = sum(float(p.market_value) for p in positions if p.currency == "USD")
    thb = sum(float(p.market_value) for p in positions if p.currency == "THB")
    total = float(snapshot.total_market_value)
    rate = None
    if snapshot.currency == "THB" and usd > 0 and total > thb:
        rate = (total - thb) / usd
    elif snapshot.currency == "USD" and thb > 0 and total > usd:
        rate = thb / (total - usd)
    return rate if rate and math.isfinite(rate) and rate > 0 else None


def convert(value, source, target, rate):
    if source == target:
        return float(value)
    if not rate or {source, target} != {"USD", "THB"}:
        return None
    return float(value) * rate if target == "THB" else float(value) / rate
