"""LBO entry price must be the REAL market price (option A, 2026-12-03).

Root cause: quick_lbo priced entry EV at a fixed 8x EBITDA. All deal
assumptions were fixed defaults and the only company input (EBITDA)
cancelled out of MOIC/IRR, so IRR was ~22% for every company and the
punchline printed "LBO 22% IRR" as a bullish signal for nearly all hot
stocks. Fix: entry EV = market cap + net debt; debt = 5x EBITDA capped
at 60% of entry EV; no market cap -> fall back to 8x EBITDA, flagged.
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from lib.fin_models import quick_lbo


def _features(ebitda, mcap, debt=0, cash=0):
    return {
        "ebitda_yi": ebitda,
        "market_cap_yi": mcap,
        "total_debt_yi": debt,
        "cash_yi": cash,
        "revenue_latest_yi": 100,
        "net_margin": 10,
    }


def test_same_ebitda_different_price_different_irr():
    """The 22%-for-everyone bug is gone: IRR must depend on the entry price."""
    cheap = quick_lbo(_features(ebitda=10, mcap=80))    # EV ~8x EBITDA
    pricey = quick_lbo(_features(ebitda=10, mcap=400))  # EV ~40x EBITDA
    assert cheap["irr_pct"] != pricey["irr_pct"]
    assert cheap["irr_pct"] > pricey["irr_pct"]
    assert pricey["irr_pct"] < 0, "40x EV/EBITDA must lose money on exit at 8x"


def test_fair_price_reproduces_old_irr():
    """At the old assumed price (EV = 8x EBITDA) IRR is still ~22%."""
    r = quick_lbo(_features(ebitda=10, mcap=80))
    assert 20 <= r["irr_pct"] <= 24, r
    assert r["entry_ev_yi"] == 80
    assert r["entry_ev_estimated"] is False


def test_cheap_company_debt_capped():
    """EV 6x EBITDA: debt capped at 60% of EV, deal still attractive."""
    r = quick_lbo(_features(ebitda=10, mcap=60))
    assert r["entry_debt_yi"] == 36  # 60% of 60, not 5x EBITDA = 50
    assert r["leverage_turns"] == 3.6
    assert r["irr_pct"] > 20


def test_no_market_cap_falls_back_flagged():
    """No market cap -> old 8x EBITDA estimate, but flagged as estimated."""
    r = quick_lbo(_features(ebitda=10, mcap=0))
    assert r["entry_ev_estimated"] is True
    assert r["entry_ev_yi"] == 80
    assert 20 <= r["irr_pct"] <= 24
    assert "估计" in r["verdict"]


def test_hot_stock_tiny_ebitda_huge_mcap():
    """Hot-stock shape (PE hundreds): LBO must show a bad deal, not 22%."""
    r = quick_lbo(_features(ebitda=1, mcap=500))
    assert r["irr_pct"] < 0, r
    assert r["pass_pe_test"] is False
