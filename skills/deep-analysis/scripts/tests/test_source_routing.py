"""数据源按比例分流：路由表 / 限流 / 熔断 / 统计 / PE-PB 校验 / 搜索跳过。

本机无 pytest，用 importlib 直接跑 test_ 函数（见 CHANGELOG 实施记录）。
"""
import time

from lib.data_source_registry import (
    CIRCUIT_BREAKER_TRIP_STREAK,
    DIM_ROUTES,
    LANE_LIMITS,
    LANE_MIN_INTERVAL_SEC,
    PE_PB_MISMATCH_THRESHOLD,
    lane_for,
    route_for,
)
from lib.data_sources import _pe_pb_mismatch
from lib.pipeline.collect import (
    _classify_outcome,
    _SourceStats,
    _record_lane_outcome,
    lane_is_tripped,
    reset_lane_breaker,
)
from lib.pipeline.process_runner import ProcessJob, ProcessOutcome, run_process_jobs


def test_routes_cover_all_dims():
    expected = {
        "0_basic", "1_financials", "2_kline", "3_macro", "4_peers",
        "5_chain", "6_fund_holders", "6_research", "7_industry",
        "8_materials", "9_futures", "10_valuation", "11_governance",
        "12_capital_flow", "13_policy", "14_moat", "15_events", "16_lhb",
        "17_sentiment", "18_trap", "19_contests", "similar_stocks",
    }
    assert set(DIM_ROUTES) == expected, set(DIM_ROUTES) ^ expected
    for dim_key, route in DIM_ROUTES.items():
        assert route.primary, dim_key
        assert route.budget >= 1, dim_key
        assert route.lane in ("mx", "xueqiu", "push2", "search", None), dim_key
    assert route_for("10_valuation").primary == "mx_api"
    assert route_for("0_basic").primary == "xq_api"
    assert route_for("14_moat").skip_when_search_dead is True


def test_lane_limits_match_scheme():
    assert LANE_LIMITS == {"mx": 2, "xueqiu": 3, "push2": 2}
    assert LANE_MIN_INTERVAL_SEC["push2"] == 2.0
    assert CIRCUIT_BREAKER_TRIP_STREAK == 2
    assert PE_PB_MISMATCH_THRESHOLD == 0.10
    assert lane_for("10_valuation") == "mx"
    assert lane_for("0_basic") == "xueqiu"
    assert lane_for("2_kline") == "push2"
    assert lane_for("14_moat") == "search"
    assert lane_for("no_such_dim") is None


def test_circuit_breaker_trips_after_two_failures():
    reset_lane_breaker()
    try:
        assert _record_lane_outcome("push2", False) is False
        assert lane_is_tripped("push2") is False
        assert _record_lane_outcome("push2", False) is True
        assert lane_is_tripped("push2") is True
        # 熔断后继续失败也不重复触发
        assert _record_lane_outcome("push2", False) is False
        assert lane_is_tripped("push2") is True
    finally:
        reset_lane_breaker()
    assert lane_is_tripped("push2") is False


def test_circuit_breaker_success_resets_streak():
    reset_lane_breaker()
    try:
        assert _record_lane_outcome("mx", False) is False
        assert _record_lane_outcome("mx", True) is False
        assert _record_lane_outcome("mx", False) is False
        assert _record_lane_outcome("mx", False) is True
    finally:
        reset_lane_breaker()


def test_circuit_breaker_missing_is_neutral():
    reset_lane_breaker()
    try:
        for _ in range(5):
            assert _record_lane_outcome("xueqiu", None) is False
        assert lane_is_tripped("xueqiu") is False
        assert _record_lane_outcome(None, False) is False
    finally:
        reset_lane_breaker()


def test_source_stats_summary():
    stats = _SourceStats()
    stats.record("mx", True, 100)
    stats.record("mx", True, 300)
    stats.record("mx", False, 50)
    stats.record("mx", None, None)
    stats.record("push2", True, 200)
    s = stats.summary()
    assert s["mx"]["calls"] == 4
    assert s["mx"]["success"] == 2
    assert s["mx"]["failure"] == 1
    assert s["mx"]["neutral"] == 1
    assert s["mx"]["success_rate"] == round(2 / 3, 3)
    assert s["mx"]["avg_latency_ms"] == 150
    assert s["push2"]["success_rate"] == 1.0
    assert s["mx"]["tripped"] is False


def test_classify_outcome():
    ok, lat = _classify_outcome(
        ProcessOutcome(key="0_basic", value=("0_basic", {"_pipeline": {"quality": "full", "latency_ms": 120}}, {})),
        {"_pipeline": {"quality": "full", "latency_ms": 120}},
    )
    assert (ok, lat) == (True, 120)
    ok, _ = _classify_outcome(
        ProcessOutcome(key="2_kline", value=("2_kline", {"_pipeline": {"quality": "missing", "latency_ms": 80}}, {})),
        {"_pipeline": {"quality": "missing", "latency_ms": 80}},
    )
    assert ok is None  # missing 是中性，不计失败
    ok, _ = _classify_outcome(
        ProcessOutcome(key="2_kline", error="fetcher timeout > 120s", timed_out=True),
        None,
    )
    assert ok is False


def test_pe_pb_mismatch():
    assert _pe_pb_mismatch(36.0, 1.0, 37.0, 1.05) is None  # 差值 <10%
    warn = _pe_pb_mismatch(36.0, 1.0, 45.0, 1.05)
    assert warn is not None and "pe_ttm" in warn and "pb" not in warn
    assert warn["pe_ttm"]["diff_pct"] == 25.0
    warn = _pe_pb_mismatch(36.0, 1.0, 36.0, 1.3)
    assert warn is not None and "pb" in warn and "pe_ttm" not in warn
    assert _pe_pb_mismatch(None, 1.0, 45.0, 1.05) is None
    assert _pe_pb_mismatch(36.0, 1.0, 37.0, None) is None  # PB 缺失且 PE 差值 <10%
    assert _pe_pb_mismatch(0, 1.0, 45.0, 1.05) is None
    assert _pe_pb_mismatch(-5.0, 1.0, 45.0, 1.05) is None  # 负 PE 不比较


def test_moat_skips_when_search_dead():
    import fetch_moat
    orig_trusted, orig_search = fetch_moat.search_trusted, fetch_moat.search
    orig_basic = fetch_moat.ds.fetch_basic
    try:
        fetch_moat.search_trusted = lambda *a, **k: []
        fetch_moat.search = lambda *a, **k: []
        fetch_moat.ds.fetch_basic = lambda ti: {"name": "测试股", "full_name": "测试股份有限公司"}
        result = fetch_moat.main("002081.SZ")
        assert result["data"].get("_skipped") == "search_unavailable"
        assert result["fallback"] is True
    finally:
        fetch_moat.search_trusted, fetch_moat.search = orig_trusted, orig_search
        fetch_moat.ds.fetch_basic = orig_basic


def test_process_runner_lane_limits():
    import time as _time
    # 本机 spawn 开销大（每个子进程 ~1s），不用绝对耗时断言并发，
    # 改用相对耗时：同样 4 个 job，有 2s 启动间隔的 push2 必须明显更慢。
    jobs = [ProcessJob(f"mx-{i}", _time.sleep, (0.5,), lane="mx") for i in range(4)]
    t0 = _time.monotonic()
    outcomes = run_process_jobs(jobs, max_workers=6, overall_timeout=30,
                                lane_limits={"mx": 2})
    mx_elapsed = _time.monotonic() - t0
    assert all(o.error is None for o in outcomes), outcomes
    assert mx_elapsed >= 0.9, mx_elapsed  # 2 批 × 0.5s，证明按上限 2 分批跑
    # 通道最小间隔：4 个 push2 job（上限 2，间隔 2s）· 启动点在 0/2/4/6s
    jobs = [ProcessJob(f"p2-{i}", _time.sleep, (0.1,), lane="push2") for i in range(4)]
    t0 = _time.monotonic()
    outcomes = run_process_jobs(jobs, max_workers=6, overall_timeout=30,
                                lane_limits={"push2": 2},
                                lane_min_interval_sec={"push2": 2.0},
                                lane_jitter_sec=0.0)
    p2_elapsed = _time.monotonic() - t0
    assert all(o.error is None for o in outcomes), outcomes
    assert p2_elapsed >= 5.8, p2_elapsed
    assert p2_elapsed > mx_elapsed + 2.0, (mx_elapsed, p2_elapsed)
