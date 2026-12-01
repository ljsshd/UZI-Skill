"""A-share swing panel (2-4 weeks) for UZI-Skill.

Branch: a-share-swing-2-4w, base main baf650d, 2026-12-01.
Design decision, recorded in docs/a-share-swing-CHANGELOG.md:
the 66-investor code is NOT deleted. Deleting it would break the
1047-test offline suite and upstream sync. Instead this module gates
the panel at runtime: when UZI_SWING=1 (or `run.py --swing`),
generate_panel() only votes with the 22 ids below, markets are A only,
and position sizing is unified (it overrides each investor's own
anecdotal sizing in investor_profile.py, which conflicts: Buffett
70%+, GHZW first position ~50%, Graham <=5%, Simons <0.5%).

Holding period: 14-28 calendar days, i.e. 10-20 trading days.
Time stop: exit if no uptrend in 10 trading days, or at 28 days.
"""
from __future__ import annotations

import math
import os

MARKETS = ("A",)
HOLDING_DAYS = (14, 28)
TIME_STOP_TRADING_DAYS = 10
MAX_HOLDINGS = 3
MAX_SAME_THEME_PCT = 50
MAX_SINGLE_PCT = 40

# 22 voting members, in the order agreed 2026-12-01.
ACTIVE_IDS = [
    # D technical trend (4)
    "livermore", "minervini", "darvas", "gann",
    # F A-share swing / trend (9, GHZW in pattern mode only)
    "zhang_mz", "sun_ge", "fang_xx", "jiao_yy", "mao_lb",
    "zuoshou", "chen_xq", "xiao_ey", "ghzw",
    # B growth, momentum only (2)
    "oneill", "lynch",
    # C macro / liquidity (2)
    "soros", "druck",
    # E China, odds / GARP only (2)
    "fengliu", "xiezhiyu",
    # G quant, momentum factor only (2)
    "shaw", "asness",
    # I AI chokepoint, A-share supply chain (1)
    "serenity",
]

# Entry confirmation only, no vote: their edge is T+1/T+2 board play,
# holding 2-4 weeks would give the board profit back.
ENTRY_ONLY_IDS = [
    "zhao_lg", "bj_cj", "liuyi_zl", "ningbo_st", "liu_sh", "wang_zr",
]

# Veto / reverse only, never a buy vote.
VETO_IDS = ["fs_wyj", "lasa", "burry", "chanos"]
# Gates, not voters.
GATE_IDS = ["marks", "dengxiaofeng", "jensen_huang"]

# Gann is kept in ACTIVE_IDS but down-weighted in the panel summary:
# its time-window rules are not falsifiable in the same way as the others.
DOWN_WEIGHTED_IDS = {"gann": 0.5}

# Total-position tiers by overall score (0-100).
# (min_score, total_pct, single_pct, label)
POSITION_TIERS = [
    (80, 70, 40, "重仓"),
    (65, 40, 30, "标准"),
    (50, 20, 10, "试探"),
    (0, 0, 0, "空仓"),
]


def is_swing_mode() -> bool:
    return os.environ.get("UZI_SWING") == "1"


def active_investors(investors=None):
    """Return only the 22 swing voters, in ACTIVE_IDS order."""
    if investors is None:
        from lib.investor_db import INVESTORS

        investors = INVESTORS
    by_id = {i["id"]: i for i in investors}
    return [by_id[i] for i in ACTIVE_IDS if i in by_id]


def position_for_score(overall: float, equity: float = 10000.0, price: float | None = None) -> dict:
    """Unified position sizing for a swing trade.

    overall: panel overall score 0-100.
    equity: total account equity in CNY (GameTrader sim: 10000).
    price: entry price, optional; when given, shares are rounded
    down to a 100-share A-share lot.
    Returns total_pct / single_pct / amount / shares / stop / targets.
    Stop: -7% from entry, or a 2% of total equity loss cap, whichever
    is tighter in price terms is applied by the caller; here we return
    the -7% price stop and the 2% equity loss budget separately.
    """
    overall = max(0.0, min(100.0, float(overall)))
    for min_score, total_pct, single_pct, label in POSITION_TIERS:
        if overall >= min_score:
            break
    amount = round(equity * single_pct / 100.0, 2)
    shares = 0
    if price and price > 0 and amount > 0:
        shares = int(amount // (price * 100)) * 100
        amount = round(shares * price, 2)
    return {
        "label": label,
        "overall": round(overall, 1),
        "total_pct": total_pct,
        "single_pct": single_pct,
        "amount_cny": amount,
        "shares": shares,
        "max_holdings": MAX_HOLDINGS,
        "max_same_theme_pct": MAX_SAME_THEME_PCT,
        "stop_loss_pct": -7.0,
        "stop_loss_price": round(price * 0.93, 2) if price else None,
        "equity_loss_budget_cny": round(equity * 0.02, 2),
        "take_profit_1_pct": 15.0,
        "take_profit_1_price": round(price * 1.15, 2) if price else None,
        "take_profit_2_pct": 25.0,
        "take_profit_2_price": round(price * 1.25, 2) if price else None,
        "holding_days": HOLDING_DAYS,
        "time_stop_trading_days": TIME_STOP_TRADING_DAYS,
        "staging": "初仓1/3，突破确认加1/3，回踩不破再加1/3",
    }


def swing_order(overall: float, symbol: str, price: float, equity: float = 10000.0) -> dict:
    """One executable swing order, in GameTrader format."""
    pos = position_for_score(overall, equity=equity, price=price)
    return {
        "symbol": symbol,
        "side": "buy" if pos["single_pct"] > 0 else "none",
        "type": "limit",
        "limitPrice": price,
        "quantity": pos["shares"],
        "position": pos,
    }
