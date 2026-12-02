"""妙想 MX 兜底（v2.15.2）：归一化 / 额度 / ddgs 优先 / 按维分流。

本机无 pytest，用 importlib 直接跑 test_ 函数（见 CHANGELOG 实施记录）。
MXClient 用 fake 替身，不产生真实 MX 调用。
"""
import os
import tempfile
from pathlib import Path

from lib import cache as _cache_mod
from lib import web_search as ws
from lib.data_source_registry import route_for


# ── fake MX 响应（形状按 2026-12-02 真实调用） ─────────────────────

_FAKE_NEWS_RESPONSE = {
    "success": True, "status": 0, "code": 0, "message": "ok",
    "data": {"requestId": "x", "message": "OK", "status": 0, "code": 0,
             "data": {"protocolType": "SEARCH_NEWS",
                      "llmSearchResponse": {"data": [
                          {"code": "NW1", "title": "常山北明连收5个涨停板",
                           "content": "2026.12.01 涨停 10.00%（文章来源：证券时报网）",
                           "date": "2026-12-02 10:00:00", "informationType": "NEWS",
                           "source": "证券时报网", "rankScore": 0.99,
                           "authorityLevel": "L1-1"},
                          {"code": "NW2", "title": "常山北明公告",
                           "content": "公司公告内容摘要",
                           "date": "2026-12-02 09:00:00", "informationType": "NOTICE",
                           "source": "巨潮资讯网", "rankScore": 0.9,
                           "authorityLevel": "L2-1"},
                      ]}}},
}

_FAKE_QUERY_RESPONSE = {
    "success": True, "status": 0, "code": 0, "message": "ok",
    "data": {"data": {"protocolType": "SEARCH_DATA",
                      "searchDataResultDTO": {"dataTableDTOList": [
                          {"entityName": "常山北明(000158.SZ)",
                           "title": "常山北明(000158.SZ)的发明专利个数、实用新型专利个数等",
                           "table": {"100000000046285": ["-", "31", "31"],
                                     "PATENTS2_100000000046285": ["-", "2", "2"],
                                     "headName": ["2026-12-02", "2026-12-01"]},
                           "nameMap": {"100000000046285": "发明专利个数",
                                       "PATENTS2_100000000046285": "实用新型专利个数"}},
                          {"entityName": "常山北明(000158.SZ)",
                           "title": "常山北明(000158.SZ)的公司亮点、公司基本信息",
                           "table": {"company_highlight": ["【经营优势或产品优势】公司具备系统集成及行业领先优势，拥有多项核心技术专利。"],
                                     "company_base_info": ["【股票代码】000158.SZ【公司简介】石家庄常山北明科技股份有限公司。"],
                                     "headName": [" "]},
                           "nameMap": {}},
                      ]}}},
}


class _FakeMXClient:
    """替身 MXClient：记录调用，不产生真实请求。"""

    def __init__(self, news=None, query=None):
        self.available = True
        self.news_calls: list[str] = []
        self.query_calls: list[str] = []
        self._news = news if news is not None else _FAKE_NEWS_RESPONSE
        self._query = query if query is not None else _FAKE_QUERY_RESPONSE

    def news_search(self, q):
        self.news_calls.append(q)
        return self._news

    def query(self, q):
        self.query_calls.append(q)
        return self._query


def _fresh_usage_file():
    fd, path = tempfile.mkstemp(prefix="mx_usage_", suffix=".json")
    os.close(fd)
    os.unlink(path)
    os.environ["UZI_MX_USAGE_FILE"] = path
    return path


def _restore_usage_env(old):
    if old is None:
        os.environ.pop("UZI_MX_USAGE_FILE", None)
    else:
        os.environ["UZI_MX_USAGE_FILE"] = old


def _cleanup_usage_file(path):
    Path(path).unlink(missing_ok=True)
    Path(path).with_suffix(".lock").unlink(missing_ok=True)
    Path(path).with_suffix(".memo.json").unlink(missing_ok=True)
    Path(path).with_suffix(".memo.lock").unlink(missing_ok=True)


# ── 解析 ───────────────────────────────────────────────────────


def test_parse_mx_news_normalizes():
    items = ws._parse_mx_news(_FAKE_NEWS_RESPONSE)
    assert len(items) == 2
    assert items[0]["title"] == "常山北明连收5个涨停板"
    assert "证券时报网" in items[0]["body"]
    assert items[0]["source"] == "mx_news"
    assert items[0]["date"] == "2026-12-02 10:00:00"
    assert items[0]["authority"] == "L1-1"
    assert items[1]["source"] == "mx_news"


def test_parse_mx_news_tolerates_bad_shapes():
    assert ws._parse_mx_news({"error": "no key"}) == []
    assert ws._parse_mx_news({}) == []
    assert ws._parse_mx_news({"data": {"data": {}}}) == []
    assert ws._parse_mx_news({"data": {"data": {"llmSearchResponse": {"data": "notalist"}}}}) == []


def test_parse_mx_query_snippets_extracts_highlights():
    items = ws._parse_mx_query_snippets(_FAKE_QUERY_RESPONSE)
    assert len(items) == 2
    assert items[0]["source"] == "mx_query"
    assert "发明专利个数" in items[0]["body"] and "31" in items[0]["body"]
    assert "公司亮点" in items[1]["title"]
    assert "经营优势" in items[1]["body"] and "核心技术" in items[1]["body"]
    assert items[1]["url"] == ""


def test_parse_mx_query_snippets_empty_on_error():
    assert ws._parse_mx_query_snippets({"error": "x"}) == []
    assert ws._parse_mx_query_snippets({}) == []


# ── 归一化 ─────────────────────────────────────────────────────


def test_mx_news_query_normalization():
    assert ws._mx_news_query("(site:xueqiu.com OR site:guba.eastmoney.com) 常山北明") == "常山北明 最新消息"
    assert ws._mx_news_query("site:xueqiu.com 常山北明") == "常山北明 最新消息"
    assert ws._mx_news_query("知乎 常山北明 股票 分析") == "常山北明 最新消息"
    assert ws._mx_news_query("小红书 常山北明 股票 推荐") == "常山北明 最新消息"
    assert ws._mx_news_query("常山北明 虚假研报 谣言") == "常山北明 最新消息"
    assert ws._mx_news_query("常山北明 老师 股神 跟单") == "常山北明 最新消息"
    # 6 个舆情平台查询归一成同一条，省额度
    plat = ["site:xueqiu.com 常山北明", "site:guba.eastmoney.com 常山北明",
            "知乎 常山北明 股票 分析", "微博 常山北明 股票",
            "小红书 常山北明 股票", "常山北明 大V 分析"]
    assert {ws._mx_news_query(q) for q in plat} == {"常山北明 最新消息"}
    # 通用查询（无股票名）原样透传，只去 site: 限定
    assert ws._mx_news_query("2026 中国 利率 货币政策 降息 汇率 大宗商品 宏观环境") == \
        "2026 中国 利率 货币政策 降息 汇率 大宗商品 宏观环境"


def test_moat_question_merged_to_one():
    qs = [
        "常山北明 上市公司 专利 核心技术 品牌壁垒 竞争优势",
        "常山北明 上市公司 客户粘性 转换成本 认证壁垒 大客户",
        "常山北明 上市公司 平台效应 网络效应 用户生态",
        "常山北明 上市公司 市场份额 行业地位 规模优势 龙头",
        "常山北明 上市公司 研发投入 研发占比 技术实力",
    ]
    merged = {ws._mx_moat_question(q) for q in qs}
    assert len(merged) == 1, merged
    q = next(iter(merged))
    assert q.startswith("常山北明 护城河")
    assert "专利" in q and "市场份额" in q and "研发投入" in q


# ── 额度 ───────────────────────────────────────────────────────


def test_daily_caps_block_and_dedupe():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    old_cap = os.environ.get("UZI_MX_NEWS_DAILY_CAP")
    path = _fresh_usage_file()
    os.environ["UZI_MX_NEWS_DAILY_CAP"] = "2"
    fake = _FakeMXClient()
    old_client = ws._MXClient
    ws._MXClient = lambda: fake
    try:
        assert len(ws._mx_news_search("常山北明 最新消息")) == 2
        assert len(ws._mx_news_search("拓维信息 最新消息")) == 2
        assert len(fake.news_calls) == 2
        blocked = ws._mx_news_search("九阳股份 最新消息")
        assert len(blocked) == 1 and "error" in blocked[0] and "额度" in blocked[0]["error"]
        assert len(fake.news_calls) == 2  # 第 3 条没发出去
        usage = ws.get_mx_fallback_usage()
        assert usage["news"]["count"] == 2
    finally:
        ws._MXClient = old_client
        if old_cap is None:
            os.environ.pop("UZI_MX_NEWS_DAILY_CAP", None)
        else:
            os.environ["UZI_MX_NEWS_DAILY_CAP"] = old_cap
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


def test_same_query_within_window_counts_once():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    path = _fresh_usage_file()
    fake = _FakeMXClient()
    old_client = ws._MXClient
    ws._MXClient = lambda: fake
    try:
        ws._mx_news_search("常山北明 最新消息")
        ws._mx_news_search("常山北明 最新消息")
        usage = ws.get_mx_fallback_usage()
        assert usage["news"]["count"] == 1
        assert usage["log"][0]["skill"] == "news"
        # memo 命中：fake（无缓存）也只被调了一次——STOCK_NO_CACHE=1 也一样
        assert len(fake.news_calls) == 1
    finally:
        ws._MXClient = old_client
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


def test_query_enrich_cap_blocks_moat():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    old_cap = os.environ.get("UZI_MX_QUERY_ENRICH_DAILY_CAP")
    path = _fresh_usage_file()
    os.environ["UZI_MX_QUERY_ENRICH_DAILY_CAP"] = "1"
    fake = _FakeMXClient()
    old_client = ws._MXClient
    ws._MXClient = lambda: fake
    try:
        assert len(ws._mx_query_snippets("常山北明 上市公司 专利 核心技术")) == 2
        blocked = ws._mx_query_snippets("拓维信息 上市公司 专利 核心技术")
        assert len(blocked) == 1 and "error" in blocked[0]
        assert len(fake.query_calls) == 1
    finally:
        ws._MXClient = old_client
        if old_cap is None:
            os.environ.pop("UZI_MX_QUERY_ENRICH_DAILY_CAP", None)
        else:
            os.environ["UZI_MX_QUERY_ENRICH_DAILY_CAP"] = old_cap
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


# ── ddgs 优先 + 按维分流（经 search() 集成） ───────────────────


def _patch_search_env(fake, ddgs_results):
    """返回 restore()：替掉 _ddg_search、_MXClient、cache（直通）。"""
    old_ddg = ws._ddg_search
    old_client = ws._MXClient
    old_cached = _cache_mod.cached
    ws._ddg_search = lambda *a, **k: ddgs_results
    ws._MXClient = lambda: fake
    _cache_mod.cached = lambda ticker, key, fn, ttl=None: fn()
    def _restore():
        ws._ddg_search = old_ddg
        ws._MXClient = old_client
        _cache_mod.cached = old_cached
    return _restore


def test_ddgs_first_mx_only_on_empty():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    path = _fresh_usage_file()
    fake = _FakeMXClient()
    ddgs_hit = [{"title": "ddgs 标题", "body": "ddgs 内容", "url": "http://x", "source": "ddgs"}]
    restore = _patch_search_env(fake, ddgs_hit)
    try:
        res = ws.search("常山北明 最新消息")
        assert res == ddgs_hit
        assert fake.news_calls == [] and fake.query_calls == []
    finally:
        restore()
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


def test_ddgs_empty_falls_back_to_mx_news():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    path = _fresh_usage_file()
    fake = _FakeMXClient()
    restore = _patch_search_env(fake, [])
    try:
        res = ws.search("常山北明 最新消息")
        assert len(res) == 2 and res[0]["source"] == "mx_news"
        assert fake.news_calls == ["常山北明 最新消息"]
    finally:
        restore()
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


def test_moat_routes_to_query_sentiment_to_news():
    old_usage = os.environ.get("UZI_MX_USAGE_FILE")
    path = _fresh_usage_file()
    fake = _FakeMXClient()
    restore = _patch_search_env(fake, [])
    try:
        res = ws.search_trusted("常山北明 上市公司 专利 核心技术 品牌壁垒 竞争优势",
                                dim_key="14_moat", max_results=6)
        assert len(res) == 2 and res[0]["source"] == "mx_query"
        assert len(fake.query_calls) == 1 and fake.news_calls == []
        assert fake.query_calls[0].startswith("常山北明 护城河")
        res2 = ws.search("常山北明 最新消息")
        assert res2[0]["source"] == "mx_news"
        assert len(fake.news_calls) == 1
    finally:
        restore()
        _restore_usage_env(old_usage)
        _cleanup_usage_file(path)


# ── 路由表 ─────────────────────────────────────────────────────


def test_registry_registers_mx_fallback():
    assert route_for("14_moat").backups == ("mx_query",)
    assert "mx_news" in route_for("17_sentiment").backups
    assert "mx_news" in route_for("18_trap").backups
    assert "mx_news" in route_for("15_events").backups
    assert "mx_news" in route_for("3_macro").backups
    assert "mx_news" in route_for("13_policy").backups
    assert route_for("14_moat").skip_when_search_dead is True
