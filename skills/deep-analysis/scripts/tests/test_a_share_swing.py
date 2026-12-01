"""A-share swing panel: 22 voters, 2-4 weeks, unified position sizing."""
from lib.a_share_swing import (
    ACTIVE_IDS, ENTRY_ONLY_IDS, VETO_IDS, MARKETS, HOLDING_DAYS,
    active_investors, position_for_score, swing_order,
)
from lib.investor_db import INVESTORS


def test_panel_is_22_and_all_exist():
    assert len(ACTIVE_IDS) == 22
    assert len(set(ACTIVE_IDS)) == 22
    ids = {i["id"] for i in INVESTORS}
    assert set(ACTIVE_IDS) <= ids
    assert len(active_investors()) == 22


def test_panel_is_a_share_only_and_swing():
    assert MARKETS == ("A",)
    assert HOLDING_DAYS == (14, 28)


def test_entry_only_and_veto_do_not_vote():
    assert not (set(ENTRY_ONLY_IDS) & set(ACTIVE_IDS))
    assert not (set(VETO_IDS) & set(ACTIVE_IDS))
    # Zhao Laoge (T+2 to T+5 board) is entry-only, not a swing voter.
    assert "zhao_lg" in ENTRY_ONLY_IDS
    # One-day reverse indicators are veto-only.
    assert "fs_wyj" in VETO_IDS and "lasa" in VETO_IDS


def test_position_tiers():
    assert position_for_score(85)["single_pct"] == 40
    assert position_for_score(85)["total_pct"] == 70
    assert position_for_score(70)["single_pct"] == 30
    assert position_for_score(55)["single_pct"] == 10
    assert position_for_score(40)["single_pct"] == 0
    # Single-stock cap is never above 40%, even at score 100.
    assert position_for_score(100)["single_pct"] <= 40


def test_position_shares_are_100_lots():
    pos = position_for_score(85, equity=10000, price=10.0)
    assert pos["shares"] == 400
    assert pos["amount_cny"] == 4000.0
    assert pos["stop_loss_price"] == 9.3
    assert pos["take_profit_1_price"] == 11.5
    assert pos["equity_loss_budget_cny"] == 200.0


def test_swing_order_format():
    order = swing_order(85, "600519.SH", 10.0, equity=10000)
    assert order["symbol"] == "600519.SH"
    assert order["side"] == "buy"
    assert order["type"] == "limit"
    assert order["quantity"] == 400
    assert swing_order(40, "600519.SH", 10.0)["side"] == "none"
