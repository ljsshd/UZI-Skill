# UZI-Skill 原生 ETF 分析改造指南

> 文档用途：供后续 AI agent、维护者和重构者快速理解当前工程，并在不破坏个股分析链路的前提下，把项目扩展为原生 ETF 分析系统。
>
> 本文是**架构定位与实施基线**，不是已经落地的功能说明。凡标记为“目标设计 / 建议”的内容均尚未实现，不能按现有能力对外宣称。

---

## 0. 文档元信息

| 项目 | 值 |
|---|---|
| 仓库 | UZI-Skill |
| 检查日期 | 2026-07-28 |
| 检查时 Git HEAD | `fce996c` |
| `package.json` 版本 | `3.9.2` |
| 检查时工作区 | 干净，无未提交修改 |
| 当前业务核心 | A 股 / 港股 / 美股个股深度分析 |
| 当前 ETF 能力 | ETF 前十大持仓批量个股分析，不是原生 ETF 分析 |
| 本文目标 | 明确现状、边界、目标架构、数据契约、迁移步骤和代码定位 |

### 0.1 路径约定

本文用 `<repo>` 表示仓库根目录。当前机器上的仓库根目录为：

```text
/Users/macos/PycharmProjects/UZI-Skill
```

业务代码的 Python import 根目录不是仓库根目录，而是：

```text
<repo>/skills/deep-analysis/scripts
```

`<repo>/run.py` 启动时会：

1. 找到 `skills/deep-analysis/scripts/`；
2. 将该目录插入 `sys.path`；
3. `chdir` 到该目录；
4. 后续代码以 `from lib...`、`import run_real_test` 的形式导入。

后续新增 ETF 模块时，正确导入形式应类似：

```python
from lib.etf.pipeline import run_etf_pipeline
```

不要写成：

```python
from skills.deep_analysis.scripts.lib.etf.pipeline import run_etf_pipeline
```

### 0.2 给后续 AI 的阅读规则

看到本文时，先区分四种标签：

- **[现状]**：已经存在于代码中，可通过静态检查确认。
- **[问题]**：现有实现的缺口或技术债务。
- **[目标设计]**：推荐的未来架构，尚未实现。
- **[待确认]**：产品语义未确定，不允许 AI 自行拍板。

开始修改前必须重新执行：

```bash
git status --short
git rev-parse --short HEAD
cat package.json | sed -n '1,40p'
```

如果 HEAD、版本或目录结构已经变化，应先校正文档，再按新代码实施。本文中的行号不作为稳定定位依据，优先按“文件路径 + 函数/类名”定位。

---

## 1. 一句话理解这个项目

UZI-Skill 当前是一条以**上市公司**为分析对象的研究流水线：

```text
证券代码
→ 多源采集公司、财务、行情、行业和事件数据
→ 提取个股特征
→ 对多个维度打分
→ 66 位投资者规则/角色视角评审
→ DCF 等机构方法
→ 综合研判
→ Bloomberg 风格 HTML 报告
```

它不是通用证券分析框架。现有数据模型、评分逻辑、评委规则和报告语义都明显假设分析对象是“有收入、利润、资产负债表、管理层和股权结构的公司”。

ETF 是一个持有资产组合并追踪某种暴露的基金载体，分析问题与个股不同：

```text
个股：公司是否优秀、盈利是否增长、估值是否便宜？
ETF：底层暴露是否值得配置、基金载体是否高质量、当前是否适合买入？
```

因此 ETF 改造不能只是给现有 22 维换标题，也不能把 ETF 的组合指标硬塞进 ROE、护城河、治理、DCF 等个股字段。

---

## 2. 当前仓库结构与入口

### 2.1 顶层入口

| 路径 | 作用 | ETF 改造关系 |
|---|---|---|
| `<repo>/run.py` | 用户 CLI 总入口、环境检查、参数解析、默认 pipeline/legacy 分流、报告打开/远程服务 | 应保留为统一入口，在这里增加证券类型路由 |
| `<repo>/AGENTS.md` | agent 工程规则和当前架构说明 | 大改后需同步更新 |
| `<repo>/skills/deep-analysis/SKILL.md` | 深度分析技能定义、执行流程、硬门槛 | ETF 能力稳定后需要补充 ETF 路径 |
| `<repo>/package.json` | 项目版本和 npm/插件元信息 | 发版时更新；当前描述仍写 51 位评委 |
| `<repo>/docs/` | 设计、数据源、测试和问题文档 | 本文位于这里 |

### 2.2 个股分析核心代码

```text
<repo>/skills/deep-analysis/scripts/
├── run_real_test.py                 # legacy stage1/stage2 与兼容 API
├── assemble_report.py               # HTML 总装配
├── compute_deep_methods.py          # 20/21/22 机构方法维度
├── fetch_*.py                       # legacy 数据抓取器
├── tests/                           # pytest 测试
├── .cache/<ticker>/                 # 每个标的中间产物
├── reports/<ticker>_<date>/         # 报告目录
└── lib/
    ├── market_router.py             # ticker 解析和 A 股证券类型识别
    ├── fund_holdings_runner.py      # ETF/LOF/基金持仓批量个股分析
    ├── investor_db.py               # 66 位投资者定义
    ├── stock_features.py            # 个股特征提取
    ├── analysis_profile.py          # lite/medium/deep 分档
    ├── pipeline/
    │   ├── run.py                   # 默认个股 pipeline 编排
    │   ├── collect.py               # 并发采集
    │   ├── score.py                 # 评分、panel、synthesis 编排
    │   ├── synthesize.py            # legacy stage2 薄包装
    │   ├── score_fns.py             # 个股纯评分函数
    │   ├── schema.py                # DimResult/Quality/FetcherSpec
    │   ├── preflight_helpers.py     # 中文名、非个股前置检查
    │   ├── fetchers/registry.py     # 21 个已注册采集维度 adapter
    │   └── renderer/                # pipeline renderer 注册机制
    └── report/
        ├── svg_primitives.py        # SVG 基础图元和颜色
        ├── dim_viz.py               # 个股维度可视化
        ├── institutional.py         # 机构分析卡片
        ├── panel_cards.py           # 评委卡片
        ├── special_cards.py         # 特殊卡片
        └── segmental.py             # 分部模型展示
```

---

## 3. 当前个股调用链

### 3.1 默认路径

[现状] `<repo>/run.py` 默认尝试新 pipeline，只有 `UZI_LEGACY=1` 才强制使用 legacy。

```mermaid
flowchart TD
    A["用户执行 python run.py TICKER"] --> B["run.py: 参数、环境、depth"]
    B --> C{"UZI_LEGACY == 1?"}
    C -- "否" --> D["lib.pipeline.run.run_pipeline"]
    C -- "是" --> L["run_real_test.stage1 / stage2"]
    D --> E["_preflight_guards"]
    E --> F["pipeline.collect.collect"]
    F --> G[".cache/TICKER/raw_data.json"]
    G --> H["pipeline.score.score_from_cache"]
    H --> I["dimensions.json + panel.json + synthesis.json"]
    I --> J["pipeline.synthesize.synthesize_and_render"]
    J --> K["run_real_test.stage2"]
    K --> M["assemble_report.assemble"]
    M --> N["reports/.../standalone.html"]
    D -. "异常" .-> L
```

### 3.2 `run_pipeline()` 的真实职责

定位：

```text
<repo>/skills/deep-analysis/scripts/lib/pipeline/run.py
```

核心函数：

```python
run_pipeline(ticker: str, resume: bool = True) -> str
```

它按顺序完成：

1. `_preflight_guards(ticker)`；
2. `pipeline_collect(...)` 并发执行 fetcher adapter；
3. 组装 legacy 兼容的 `raw_data.json`；
4. `score_from_cache(ticker)`；
5. `synthesize_and_render(ticker)`；
6. 返回 HTML 报告路径。

它仍然依赖 legacy 模块：

- collector adapter 调用 `fetch_*.py`；
- scoring 调用 `run_real_test` re-export 的纯函数；
- rendering 调用 `run_real_test.stage2()`；
- stage2 最终调用 `assemble_report.py`。

所以目前是“新编排壳 + legacy 业务内核”，不是完全解耦的新架构。

### 3.3 采集阶段

定位：

```text
<repo>/skills/deep-analysis/scripts/lib/pipeline/collect.py
<repo>/skills/deep-analysis/scripts/lib/pipeline/fetchers/registry.py
<repo>/skills/deep-analysis/scripts/lib/pipeline/schema.py
```

`collect()` 负责：

- 按依赖关系分波次运行 fetcher；
- 使用线程池并发；
- 支持 resume；
- 将 legacy fetcher 结果转成 `DimResult`；
- 汇总顶层溢出字段；
- 输出兼容旧格式的字典。

`DimResult` 是目前最值得复用的基础设施：

```python
@dataclass
class DimResult:
    dim_key: str
    data: dict[str, Any]
    source: str
    quality: Quality
    error: str | None
    data_gaps: list[str]
    cached: bool
    latency_ms: int | None
    top_level_fields: dict[str, Any]
```

数据质量状态：

```text
full     必需字段齐全
partial  部分必需或可选字段缺失
missing  抓取成功但无有效数据
error    网络、解析或执行错误
```

`DimResult.to_dict()` 会把新增元数据放入 `_pipeline` 命名空间，从而兼容 legacy `raw_data.json`。

### 3.4 当前采集维度

[现状] registry 实际注册了 21 个 fetcher key：

```text
0_basic
1_financials
2_kline
3_macro
4_peers
5_chain
6_fund_holders
6_research
7_industry
8_materials
9_futures
10_valuation
11_governance
12_capital_flow
13_policy
14_moat
15_events
16_lhb
17_sentiment
18_trap
19_contests
```

另有三个计算维度：

```text
20_valuation_models
21_research_workflow
22_deep_methods
```

[问题] “22 维”在文档、代码和实际数据对象之间并不严格一一对应：

- 编号 `6` 同时存在 `6_fund_holders` 与 `6_research`；
- registry 有 21 个采集 key；
- 另外计算 20、21、22 三个维度；
- 下游有些地方按“22 维”作为产品文案，有些地方按 key 使用。

ETF 新设计不要继承这种编号歧义。ETF 维度应使用稳定、可读、无序号冲突的 key，例如：

```text
profile
benchmark
nav_premium
tracking
liquidity
fund_flow
holdings
lookthrough
style
peer_comparison
risk
suitability
```

展示顺序单独维护，不要把顺序编码进业务主键。

### 3.5 特征、评分、评委和机构模型

| 模块 | 主要入口 | 强个股假设 |
|---|---|---|
| `lib/stock_features.py` | `extract_features(raw)` | ROE、利润率、收入增速、债务、估值、治理等公司字段 |
| `lib/pipeline/score_fns.py` | `score_dimensions(raw)` | 财务、同行公司、产业链、管理层、护城河等 |
| `lib/pipeline/score_fns.py` | `generate_panel(dims_scored, raw)` | 投资者规则映射到个股特征 |
| `compute_deep_methods.py` | `compute_dim_20/21/22` | DCF、Comps、LBO、三表等公司估值模型 |
| `assemble_report.py` | `assemble(...)` | 个股维度卡片、投资者 panel 和机构模型 |

[现状] `lib.investor_db.INVESTORS` 运行时共有 66 人，而部分注释、文案和 `package.json` 仍写 50 或 51。

当前分组：

| 流派 | 人数 |
|---|---:|
| A 价值派 | 6 |
| B 成长派 | 9 |
| C 宏观派 | 7 |
| D 技术派 | 4 |
| E 中国价投 | 7 |
| F A 股游资 | 24 |
| G 量化系统派 | 4 |
| H 科技领袖派 | 4 |
| I Serenity 卡位猎手 | 1 |
| 合计 | 66 |

这类文案不一致应独立清理，不应混入 ETF V1 主改造造成范围膨胀。

### 3.6 缓存和报告产物

运行根入口后，当前工作目录会切换到：

```text
<repo>/skills/deep-analysis/scripts
```

主要产物：

```text
.cache/<ticker>/raw_data.json
.cache/<ticker>/dimensions.json
.cache/<ticker>/panel.json
.cache/<ticker>/synthesis.json
.cache/<ticker>/agent_analysis.json       # 深度 agent 路径可写
reports/<ticker>_<date>/standalone.html
```

ETF 原生管道必须避免与同代码个股缓存发生 schema 冲突。推荐增加资产类型命名空间：

```text
.cache/etf/<canonical_ticker>/raw_data.json
.cache/etf/<canonical_ticker>/features.json
.cache/etf/<canonical_ticker>/scores.json
.cache/etf/<canonical_ticker>/synthesis.json
reports/etf/<canonical_ticker>_<date>/standalone.html
```

不要让 ETF 和股票共用 `.cache/<ticker>/raw_data.json` 后仅靠字段猜类型。

---

## 4. 当前 ETF 路径：它实际做了什么

### 4.1 当前 A 股 ETF 调用链

```mermaid
flowchart TD
    A["输入 A 股 ETF 代码"] --> B["run.py 尝试 run_pipeline"]
    B --> C["pipeline._preflight_guards"]
    C --> D["classify_security_type 返回 etf"]
    D --> E["抛 ValueError，run.py 回退 legacy"]
    E --> F["preflight_helpers._check_non_stock_security"]
    F --> G["akshare.fund_portfolio_hold_em"]
    G --> H["提取最新一期前 10 大持仓"]
    H --> I["返回 non_stock_security + top_holdings"]
    I --> J["fund_holdings_runner.confirm_and_run_holdings"]
    J --> K{"用户确认分析多少只"}
    K --> L["逐只调用股票 run_pipeline"]
    L --> M["每只成分股生成个股报告"]
    M --> N["fund-holdings-summary.html"]
```

关键定位：

| 路径 | 符号 | 当前职责 |
|---|---|---|
| `lib/market_router.py` | `classify_security_type()` | 按 A 股代码前缀和基金名清单识别 stock/etf/lof/mutual_fund/convertible_bond |
| `lib/pipeline/run.py` | `_preflight_guards()` | A 股 ETF/LOF/基金/转债进入 pipeline 前主动抛错，触发 legacy fallback |
| `lib/pipeline/preflight_helpers.py` | `_check_non_stock_security()` | 非个股 early-exit；基金类额外抓前十大持仓 |
| `run.py` | `main()` 中两处 fund 分支 | 对 ETF/LOF/基金调用持仓 runner |
| `lib/fund_holdings_runner.py` | `confirm_and_run_holdings()` | 用户确认后逐只运行个股 pipeline |
| `lib/fund_holdings_runner.py` | `_generate_summary_html()` | 生成持仓个股报告索引页 |

### 4.2 当前能力的准确名称

当前功能应该称为：

> ETF / 基金前十大持仓批量个股分析器

不能称为：

> ETF 深度分析器

因为当前汇总页只展示：

- 持仓排名；
- 股票名称与代码；
- 占净值比例；
- 个股报告是否生成；
- 个股报告链接。

它没有对 ETF 本身形成结构化分析。

### 4.3 当前 ETF 明确缺失的数据与判断

#### 基金载体

- 基金成立日、上市日、基金公司、基金经理；
- 资产净值、份额和规模变化；
- 管理费、托管费、综合费率；
- 申赎机制和最小申赎单位；
- 做市商、成交额、换手率、买卖价差；
- NAV、IOPV、实时或收盘溢折价；
- 跟踪误差、跟踪差异；
- 份额申赎和资金净流入。

#### 底层暴露

- 跟踪指数及指数编制规则；
- 成分股数量、权重上限、调仓频率；
- 行业、主题、地域、市值风格暴露；
- 前十大集中度、HHI；
- 穿透后的 PE、PB、ROE、盈利增速；
- 指数盈利周期和估值历史分位；
- 指数调入调出风险。

#### 产品选择和交易判断

- 同指数 ETF 横向比较；
- 规模、费率、流动性和跟踪质量综合比较；
- 是否存在更优替代品；
- 当前配置价值与交易时点；
- 适合什么账户、周期和风险承受能力。

### 4.4 当前实现风险

1. **只依赖单一路径抓持仓**
   主要使用 `akshare.fund_portfolio_hold_em(symbol=...)`，源故障时 ETF 主流程无法继续。

2. **最新报告期选择隐含排序假设**
   当前使用 `df["季度"].iloc[0]`，默认数据源已按最新期倒序。若顺序变化，会错误选择旧报告期。

3. **只取前十大持仓**
   对宽基可能勉强用于快照，对行业/主题 ETF 仍不足以计算完整集中度、风格和穿透估值。

4. **没有权重聚合个股结果**
   汇总页只链接报告，不会按 ETF 权重汇总个股评分，也不会计算覆盖率。

5. **资产类型识别主要面向 A 股代码**
   `_preflight_guards()` 仅在 `ti.market == "A"` 时调用分类。港股和美股 ETF 代码可能进入个股管道，被错误套用公司分析逻辑。

6. **基金类别边界混合**
   ETF、LOF、开放式基金目前共享“拉持仓 → 跑个股”的路径，但三者交易机制、NAV 数据、费用和适用指标并不相同。

7. **报告文案仍写 51 位评委**
   当前运行时是 66 位，文案会误导用户，也说明产品描述与运行模型存在漂移。

---

## 5. ETF 改造的核心判断

### 5.1 不应做的方案

#### 方案 A：直接让 ETF 绕过 preflight，进入股票 pipeline

这是最危险的改法。它会让 ETF 被评分：

- ROE；
- 毛利率；
- 资产负债率；
- 管理层治理；
- 护城河；
- 公司 DCF；
- 龙虎榜；
- 股东和基金持仓。

这些字段对 ETF 没有同等语义。即使代码不报错，输出也会形成“看起来完整、实际错误”的报告。

#### 方案 B：复用股票字段但偷偷改变含义

例如把 ETF 穿透 PE 写入现有 `pe_ttm`，把基金规模变化写入营收增速，或者把跟踪误差写入经营风险，都会破坏 schema 语义。

必须显式区分：

```json
{
  "etf_market_price": 1.234,
  "nav_per_unit": 1.228,
  "premium_discount_pct": 0.49,
  "lookthrough_pe_ttm": 18.6,
  "lookthrough_pb": 2.1
}
```

不要使用含糊字段：

```json
{
  "price": 1.234,
  "pe_ttm": 18.6
}
```

除非 schema 上下文已经明确这是 ETF 专属对象。

#### 方案 C：一开始覆盖所有 ETF/基金品类

股票 ETF、债券 ETF、商品 ETF、跨境/QDII ETF、货币 ETF、主动 ETF、杠杆/反向产品的风险模型和数据源不同。V1 全覆盖会导致大量分支、空字段和错误评分。

### 5.2 推荐方案

保持个股管道稳定，新增一条并行的 ETF 原生管道：

```mermaid
flowchart TD
    A["统一 CLI 输入"] --> B["SecurityProfile 证券画像"]
    B --> C{"asset_type"}
    C -- "stock" --> S["现有 stock pipeline"]
    C -- "etf" --> E["新增 native ETF pipeline"]
    C -- "lof/mutual_fund/bond/..." --> U["明确提示暂不支持或进入各自管道"]
    E --> EC["ETF collect"]
    EC --> EF["ETF feature engineering"]
    EF --> ES["三层评分"]
    ES --> EY["ETF synthesis"]
    EY --> ER["ETF report"]
    EY --> O{"是否启用成分股深挖"}
    O -- "是" --> H["现有 fund_holdings_runner / stock pipeline"]
    O -- "否" --> ER
```

设计原则：

1. 股票和 ETF 共享基础设施，不共享错误的业务语义；
2. 证券类型先路由，再进入资产专属 pipeline；
3. 数据采集、特征、评分、综合、渲染分层；
4. 原始字段与派生字段分开；
5. 每个数值保留来源、日期、口径和质量；
6. 报告必须区分“底层资产判断”和“ETF 产品判断”；
7. 成分股深挖是可选增强，不是 ETF 主路径。

---

## 6. 建议的 V1 产品边界

### 6.1 推荐 V1

> 仅支持中国境内交易所上市的被动股票型 ETF。

建议纳入：

- 沪深宽基 ETF；
- 行业 ETF；
- 主题 ETF；
- 策略/Smart Beta 股票 ETF，但需能取得明确指数规则。

建议暂不纳入：

- 债券 ETF；
- 商品 ETF；
- 黄金/原油等非股票资产 ETF；
- QDII/跨境 ETF；
- 货币 ETF；
- 主动管理 ETF；
- 杠杆或反向产品；
- LOF；
- 场外开放式基金。

原因不是这些品类不重要，而是它们需要不同的核心模型：

| 品类 | 核心额外模型 |
|---|---|
| 债券 ETF | 久期、凸性、信用利差、评级、到期收益率 |
| 商品 ETF | 现货/期货结构、展期损益、基差、库存 |
| QDII/跨境 ETF | 汇率、时区错位、额度、跨市场溢价 |
| 货币 ETF | 七日年化、流动性、信用和回购暴露 |
| 主动 ETF | 基金经理、换手、主动风险、风格漂移 |
| 杠杆/反向 ETF | 每日再平衡、波动损耗、路径依赖 |

### 6.2 [待确认] V1 服务的主要决策

后续实施前必须确认报告主要服务哪类决策：

1. **资产配置**：是否配置这个指数/主题；
2. **产品选择**：同一指数下选哪只 ETF；
3. **交易择时**：当前是否适合买，买入区间是什么；
4. **组合管理**：已有 ETF 是否继续持有、加减仓或替换；
5. **研究解释**：解释 ETF 持有什么、风险来自哪里。

推荐优先级：

```text
资产配置判断
> 同指数产品选择
> 风险与适配性
> 中期择时
> 日内交易信号
```

没有确认前，不应把 ETF V1 做成纯短线信号工具。

---

## 7. ETF 的正确分析模型

ETF 不能只给一个不透明总分。推荐至少输出三个相互独立的分数。

### 7.1 底层暴露分 `exposure_score`

回答：

> 这个 ETF 所代表的指数、行业、主题或策略，是否值得配置？

建议构成：

- 长中短期趋势；
- 指数盈利增长；
- 穿透估值及历史分位；
- 行业景气和政策环境；
- 成分质量；
- 集中度和结构性风险；
- 风格因子暴露；
- 最大回撤、波动率、下行风险。

### 7.2 基金载体质量分 `vehicle_score`

回答：

> 如果要买这个暴露，这只 ETF 是不是一个好的实现工具？

建议构成：

- 基金规模及稳定性；
- 日均成交额；
- 买卖价差；
- 跟踪误差和跟踪差异；
- 管理费、托管费及总费率；
- 溢折价稳定性；
- 份额和资金流稳定性；
- 成立年限；
- 基金公司与运作风险；
- 同指数替代品比较。

### 7.3 当前交易时点分 `timing_score`

回答：

> 当前价格和市场状态是否适合建立或增加仓位？

建议构成：

- 趋势阶段；
- 均线结构；
- 动量；
- 波动状态；
- 回撤位置；
- 估值分位；
- 近期资金流；
- 溢折价异常；
- 拥挤度。

### 7.4 最终输出不要简单平均

总建议应显式展示决策结构：

```json
{
  "exposure_score": 74,
  "vehicle_score": 88,
  "timing_score": 56,
  "decision": "底层暴露值得中期配置，产品质量优秀，但当前时点一般，建议分批而非追涨",
  "confidence": 0.78
}
```

一个高质量 ETF 可能追踪了当前不值得配置的赛道；一个值得配置的指数也可能对应一只规模太小、流动性差的 ETF。三个分数不能互相替代。

---

## 8. 建议的 ETF V1 分析维度

### 8.1 维度总表

| key | 中文名 | 核心问题 | 主要归属 |
|---|---|---|---|
| `profile` | 基金画像 | 它是什么产品，跟踪什么，谁管理，费用多少 | vehicle |
| `benchmark` | 指数与规则 | 指数如何选样、加权和调仓 | exposure |
| `market_trend` | 行情与回撤 | 当前趋势、波动、回撤状态如何 | timing/exposure |
| `nav_premium` | 净值与溢折价 | 市价相对 NAV/IOPV 是否异常 | vehicle/timing |
| `liquidity` | 流动性 | 能否低成本买卖 | vehicle |
| `tracking` | 跟踪质量 | 是否可靠复制指数 | vehicle |
| `fund_flow` | 规模、份额和资金流 | 资金是否持续进入或退出 | vehicle/timing |
| `holdings` | 持仓结构 | 持有什么、集中度多高 | exposure |
| `lookthrough` | 穿透基本面与估值 | 组合整体贵不贵、质量如何 | exposure |
| `style_exposure` | 风格因子 | 大小盘、价值成长、质量动量暴露 | exposure |
| `peer_comparison` | 同类产品比较 | 是否有更优 ETF 替代 | vehicle |
| `risk_suitability` | 风险与适配性 | 适合谁、以何种仓位和周期持有 | decision |

### 8.2 关键字段建议

#### `profile`

```json
{
  "fund_name": "示例 ETF",
  "ticker": "510000.SH",
  "exchange": "SSE",
  "asset_class": "equity",
  "management_style": "passive",
  "strategy_type": "broad_market",
  "benchmark_name": "示例指数",
  "benchmark_code": "000000.CSI",
  "inception_date": "2020-01-01",
  "listing_date": "2020-01-10",
  "fund_company": "示例基金公司",
  "fund_manager": ["基金经理A"],
  "management_fee_pct": 0.15,
  "custody_fee_pct": 0.05,
  "total_expense_ratio_pct": null,
  "aum_cny": 12345678900,
  "shares_outstanding": 9876543210
}
```

#### `benchmark`

```json
{
  "index_provider": "CSI",
  "universe": "沪深市场股票",
  "selection_method": "流动性筛选后按自由流通市值选样",
  "weighting_method": "free_float_market_cap",
  "constituent_count": 300,
  "single_name_cap_pct": null,
  "rebalance_frequency": "semiannual",
  "next_rebalance_date": null,
  "methodology_url": null,
  "methodology_as_of": "2026-06-30"
}
```

#### `nav_premium`

```json
{
  "market_price": 1.234,
  "nav_per_unit": 1.228,
  "iopv": null,
  "premium_discount_pct": 0.49,
  "premium_discount_20d_mean_pct": 0.12,
  "premium_discount_20d_max_abs_pct": 0.83,
  "as_of": "2026-07-28T15:00:00+08:00"
}
```

#### `liquidity`

```json
{
  "turnover_cny_1d": 350000000,
  "turnover_cny_20d_avg": 280000000,
  "turnover_rate_pct": 2.4,
  "bid_ask_spread_bps": 4.2,
  "amihud_illiquidity": null,
  "liquidity_tier": "high"
}
```

#### `tracking`

必须区分：

```text
跟踪差异 tracking_difference：ETF 收益 - 指数收益，反映长期偏离方向
跟踪误差 tracking_error：主动收益的波动，反映复制稳定性
```

建议字段：

```json
{
  "tracking_difference_1y_pct": -0.42,
  "tracking_error_1y_pct": 0.68,
  "tracking_difference_3y_annualized_pct": -0.51,
  "tracking_error_3y_pct": 0.74,
  "benchmark_return_1y_pct": 8.1,
  "fund_nav_return_1y_pct": 7.68,
  "calculation_frequency": "daily",
  "annualization_factor": 252
}
```

#### `fund_flow`

ETF 资金流建议优先从份额变化推导，避免把二级市场成交额误当净流入：

```json
{
  "shares_current": 9876543210,
  "shares_change_1d": 120000000,
  "shares_change_5d": 260000000,
  "shares_change_20d": -80000000,
  "estimated_net_flow_1d_cny": 147360000,
  "estimated_net_flow_5d_cny": 318000000,
  "aum_change_20d_pct": 3.2
}
```

估算资金流时必须记录公式和价格口径，不能只存最终数字。

#### `holdings`

```json
{
  "report_date": "2026-06-30",
  "constituent_count": 300,
  "coverage_weight_pct": 99.4,
  "top10_weight_pct": 27.8,
  "hhi": 0.018,
  "largest_holding_weight_pct": 5.4,
  "holdings": [
    {
      "ticker": "600000.SH",
      "name": "示例公司",
      "weight_pct": 5.4,
      "sector": "金融",
      "as_of": "2026-06-30"
    }
  ]
}
```

HHI 口径必须统一。若权重使用 0–1：

```text
HHI = Σ(weight_i²)
```

若权重使用百分数，需要先除以 100，避免结果放大一万倍。

#### `lookthrough`

```json
{
  "coverage_weight_pct": 91.2,
  "pe_ttm_harmonic": 18.6,
  "pe_forward_harmonic": null,
  "pb_weighted": 2.1,
  "roe_weighted_pct": 13.4,
  "revenue_growth_weighted_pct": 8.7,
  "earnings_growth_weighted_pct": 10.2,
  "dividend_yield_weighted_pct": 2.3,
  "loss_making_weight_pct": 4.8,
  "negative_pe_weight_pct": 4.8
}
```

PE 聚合不能默认使用简单加权平均。对可比且 PE 为正的成分，组合 PE 更适合用盈利收益率聚合：

```text
portfolio_earnings_yield = Σ(weight_i / PE_i)
portfolio_PE = covered_weight / portfolio_earnings_yield
```

必须同时输出：

- 有效覆盖权重；
- 亏损成分权重；
- 排除负 PE/缺失 PE 的处理规则。

#### `peer_comparison`

同类比较首先按“同一跟踪指数”分组，其次才是相似主题：

```json
{
  "comparison_scope": "same_benchmark",
  "peers": [
    {
      "ticker": "510001.SH",
      "aum_cny": 20000000000,
      "turnover_20d_avg_cny": 500000000,
      "management_fee_pct": 0.15,
      "tracking_error_1y_pct": 0.55,
      "spread_bps": 3.1
    }
  ],
  "best_alternative": "510001.SH",
  "switch_reason": "同指数、规模更大、价差更窄、跟踪误差更低"
}
```

### 8.3 所有时间序列字段的最小要求

每条可变化数据至少包含：

```text
value
as_of
period_start / period_end（如适用）
frequency
source
calculation_method（派生指标）
quality
```

不允许把不同日期的 NAV、价格、指数收益和持仓权重混在一起计算而不披露日期错位。

---

## 9. 建议的模块边界

### 9.1 目录结构

[目标设计]

```text
<repo>/skills/deep-analysis/scripts/lib/etf/
├── __init__.py
├── schema.py                 # ETF 原始数据、特征、评分和综合结果 schema
├── profile.py                # ETF 类型识别与 V1 支持范围判定
├── pipeline.py               # run_etf_pipeline 编排入口
├── collect.py                # ETF collector 编排
├── features.py               # 派生指标与组合穿透计算
├── score.py                  # exposure/vehicle/timing 三层评分
├── synthesize.py             # 最终建议、风险、买入逻辑、替代品
├── cache.py                  # ETF cache 路径和 schema_version
├── providers/
│   ├── __init__.py
│   ├── registry.py           # ETF 数据源注册表
│   ├── fund_profile.py
│   ├── benchmark.py
│   ├── nav.py
│   ├── market.py
│   ├── holdings.py
│   ├── shares.py
│   └── peers.py
└── report/
    ├── __init__.py
    ├── assemble.py
    ├── overview.py
    ├── exposure.py
    ├── vehicle.py
    ├── holdings.py
    ├── peer_table.py
    └── risk.py
```

测试建议：

```text
<repo>/skills/deep-analysis/scripts/tests/etf/
├── test_profile.py
├── test_schema.py
├── test_collect.py
├── test_features.py
├── test_tracking.py
├── test_lookthrough.py
├── test_score.py
├── test_peer_comparison.py
├── test_pipeline.py
└── test_report.py
```

### 9.2 模块职责

#### `etf/profile.py`

只回答：

- 这是 ETF 吗；
- 属于哪一类 ETF；
- V1 是否支持；
- 规范化代码是什么；
- 跟踪什么 benchmark。

不要在这里抓完整持仓或运行分析。

建议返回：

```python
@dataclass(frozen=True)
class SecurityProfile:
    raw_input: str
    canonical_ticker: str
    market: str
    asset_type: str
    fund_structure: str | None
    asset_class: str | None
    management_style: str | None
    strategy_type: str | None
    benchmark_code: str | None
    supported: bool
    unsupported_reason: str | None
```

#### `etf/collect.py`

只负责：

- 根据 profile 选择 provider；
- 并发或按依赖顺序采集；
- 标记来源和数据质量；
- 缓存原始结果；
- 不做评分。

#### `etf/features.py`

只做确定性派生计算：

- 收益率；
- 波动率；
- 最大回撤；
- tracking difference/error；
- HHI；
- 组合估值；
- 风格暴露；
- 资金流估算；
- 同类排名。

该层必须可在无网络环境下用 fixture 测试。

#### `etf/score.py`

输入只应是标准化 features，不应直接解析 provider 原始响应。

输出至少包含：

```python
@dataclass
class ScoreComponent:
    key: str
    score: float | None
    weight: float
    confidence: float
    reasons_positive: list[str]
    reasons_negative: list[str]
    data_gaps: list[str]

@dataclass
class ETFScorecard:
    exposure_score: float | None
    vehicle_score: float | None
    timing_score: float | None
    components: list[ScoreComponent]
```

缺数据时不要自动给中性分。应使用 `None + confidence`，防止“数据缺失”伪装成“表现中性”。

#### `etf/synthesize.py`

负责将分数和事实转为：

- 一句话定位；
- 配置建议；
- 产品选择建议；
- 择时建议；
- Top 看多/看空理由；
- 关键风险；
- 适合/不适合人群；
- 替代 ETF；
- 需要继续观察的指标。

它不得重新抓数据，也不得偷偷修正 feature。

#### `etf/report/`

ETF 报告独立于个股维度 renderer。可以复用 CSS、颜色、SVG primitives，但不复用个股卡片的字段语义。

---

## 10. 可以复用与不能复用的代码

### 10.1 建议直接复用

| 能力 | 当前路径 | 复用方式 |
|---|---|---|
| 根 CLI 和报告后处理 | `<repo>/run.py` | 保留统一入口，增加资产路由 |
| ticker 基础解析 | `lib/market_router.py` | 可复用语法解析，但资产分类需增强 |
| `DimResult`/`Quality` | `lib/pipeline/schema.py` | 可泛化或直接复用到 ETF collector |
| Fetcher 超时/并发思路 | `lib/pipeline/collect.py` | 复用机制，不复用股票 registry |
| 网络 preflight | `lib/network_preflight.py` 等 | 复用连通性检测与错误记录 |
| provider 基础设施 | `lib/providers/` | 评估后复用统一 HTTP/K 线能力 |
| K 线采集 | `fetch_kline.py` 或 provider 层 | ETF 与股票都需要行情，但需确认字段口径 |
| cache 写入模式 | pipeline cache 实现 | 新增 `etf` 命名空间和 schema version |
| SVG 基础图元 | `lib/report/svg_primitives.py` | 复用纯视觉原语 |
| 现有 stock pipeline | `lib/pipeline/run.py` | 作为可选成分股 drill-down |
| 持仓批处理 | `lib/fund_holdings_runner.py` | 后续改为 ETF 报告中的可选增强入口 |

### 10.2 不应直接复用

| 模块 | 原因 |
|---|---|
| `lib/stock_features.py` | 强依赖公司财务、估值、治理等字段 |
| `lib/pipeline/score_fns.py::score_dimensions` | 权重和规则均为个股设计 |
| `generate_panel()` 的现有规则映射 | 评委方法映射的是个股特征，不是 ETF 特征 |
| `compute_deep_methods.py` | DCF/LBO/三表等不适用于 ETF 载体 |
| 个股 data-integrity required fields | 会把 ETF 合法空字段判为数据缺失 |
| `lib/report/dim_viz.py` | 图表和文案以个股 22 维为中心 |
| 个股 `agent_analysis.json` schema | 维度名和 narrative 结构与 ETF 不一致 |

### 10.3 可复用但必须加适配层

- 行情 provider：相同接口不等于相同业务口径；
- 证券分类：当前主要靠 A 股代码前缀，需支持资产画像；
- 投资者 panel：可保留表现形式，但必须重做 ETF 规则；
- 报告 shell：可复用页面骨架，不能复用个股章节；
- 持仓：当前是基金定期报告口径，不等于指数最新成分口径；
- peers：ETF 同类必须优先按 benchmark，而非行业。

---

## 11. 证券路由的目标形态

### 11.1 当前问题

当前路由把“市场解析”和“资产类型识别”混在一起：

- `parse_ticker()` 主要判断 A/H/U；
- `classify_security_type()` 主要处理 6 位 A 股代码；
- pipeline 只对 `market == "A"` 进行非股票阻断；
- 港美 ETF 可能被误判为股票。

### 11.2 推荐接口

[目标设计]

```python
def resolve_security(raw_input: str) -> SecurityProfile:
    """解析市场、资产类型、基金结构和策略类型，不执行完整分析。"""
```

根入口只依赖它做路由：

```python
profile = resolve_security(args.ticker)

if profile.asset_type == "stock":
    return run_pipeline(profile.canonical_ticker, resume=resume)

if profile.asset_type == "etf" and profile.supported:
    return run_etf_pipeline(profile, resume=resume)

raise UnsupportedSecurityError(profile.unsupported_reason)
```

### 11.3 路由行为必须可测试

至少覆盖：

```text
510300.SH   → A 股被动股票 ETF → ETF pipeline
159919.SZ   → A 股被动股票 ETF → ETF pipeline
501xxx      → LOF → V1 不支持，明确说明
110011      → 开放式基金 → V1 不支持，不误判为转债
AAPL        → 美股股票 → stock pipeline
SPY         → 美股 ETF → 识别为 ETF，但 V1 若不支持应明确拒绝
00700.HK    → 港股股票 → stock pipeline
港股 ETF 代码 → 识别为 ETF，但按 V1 边界处理
```

不能依赖“进入股票抓取失败后再猜它是不是 ETF”。资产类型应在昂贵采集前确定。

---

## 12. ETF 数据契约建议

### 12.1 原始结果容器

可以复用 `DimResult` 思路，但建议 ETF cache 顶层显式带 schema：

```json
{
  "schema_name": "uzi.etf.raw",
  "schema_version": "1.0.0",
  "asset_type": "etf",
  "ticker": "510300.SH",
  "generated_at": "2026-07-28T16:00:00+08:00",
  "security_profile": {},
  "dimensions": {
    "profile": {
      "data": {},
      "source": "provider:function",
      "_pipeline": {
        "quality": "full",
        "data_gaps": [],
        "latency_ms": 120,
        "cached": false,
        "error": null
      }
    }
  }
}
```

### 12.2 数据类型约定

- 金额：数值 + 明确币种字段；
- 比率：字段名统一以 `_pct` 或 `_bps` 结尾；
- 0–1 权重：字段名用 `_weight`；
- 0–100 百分数：字段名用 `_weight_pct`；
- 日期：ISO `YYYY-MM-DD`；
- 时间：带时区 ISO 8601；
- 缺失：`null`，不要使用 `"—"`；
- 展示格式：只在 renderer 层生成 `"—"`、百分号和货币符号；
- 来源：使用 `provider:function` 或可稳定追踪的 source id；
- 派生值：记录 `calculation_method` 和输入覆盖率。

### 12.3 缓存版本

ETF schema 仍在早期演进，必须带 `schema_version`。读取缓存时：

```text
版本一致       → 可 resume
可迁移旧版本   → 显式 migration 后 resume
不兼容版本     → 重新采集，不要静默读取
```

不要只用“文件存在”判断缓存可复用。

### 12.4 数据新鲜度

不同维度应有不同 TTL：

| 数据 | 建议新鲜度逻辑 |
|---|---|
| 实时/收盘价格、IOPV、溢折价 | 交易时段分钟级或收盘后当日 |
| 成交额、价差、K 线 | 日级 |
| ETF 份额 | 日级 |
| NAV | 日级 |
| 基金规模 | 日级或定期披露，标明口径 |
| 持仓 | 按披露日/指数成分更新日 |
| 指数编制方案 | 版本化，变更时更新 |
| 费率、基金经理 | 日级检查或事件驱动 |
| 穿透财务 | 跟随成分股财报更新 |

不能用一个统一 TTL 控制所有维度。

---

## 13. 评分设计原则

### 13.1 分数与置信度分离

每个分项同时输出：

```text
score       表现好坏
confidence  数据覆盖和可靠程度
```

例子：

```json
{
  "score": 82,
  "confidence": 0.35,
  "data_gaps": ["bid_ask_spread_bps", "tracking_error_3y_pct"]
}
```

这表示已知数据偏好，但证据不足。不能把置信度低的 82 分当成确定判断。

### 13.2 缺失值处理

禁止：

```python
value = data.get("tracking_error") or 0
```

因为 `0` 是极佳表现，而缺失不是极佳表现。

应使用：

```python
value = data.get("tracking_error")
if value is None:
    component.score = None
    component.data_gaps.append("tracking_error")
```

聚合时只对有效分项重新归一权重，并降低总置信度。

### 13.3 评分阈值的来源

阈值分三类：

1. **绝对阈值**：如费率、价差、跟踪误差；
2. **同类分位**：如规模、成交额、资金流；
3. **历史分位**：如估值、波动、溢折价。

不要把所有 ETF 用同一绝对阈值比较。例如宽基和窄主题 ETF 的合理波动率不同，同指数产品比较比跨品类比较更有意义。

### 13.4 建议权重只是初始假设

[待确认] 可用下面的 V1 起始权重做讨论，不应未经确认直接固化：

```text
exposure_score
  估值与盈利质量       25%
  趋势与回撤           20%
  行业/主题景气        20%
  持仓集中与结构       15%
  风格暴露             10%
  长期风险收益         10%

vehicle_score
  跟踪质量             25%
  流动性与价差         25%
  规模与稳定性         20%
  费率                 15%
  溢折价稳定性         10%
  管理运作             5%

 timing_score
  趋势结构             30%
  动量                 20%
  估值位置             20%
  资金流               15%
  波动与回撤位置       10%
  溢折价异常           5%
```

### 13.5 买入区间语义

ETF 不应照搬个股 DCF 安全边际买入价。买入区间可以来自：

- 指数估值历史分位；
- 技术支撑和回撤区间；
- 波动率调整后的分批网格；
- NAV 溢折价约束；
- 目标资产配置偏离度。

报告必须说明区间依据，不要输出一个没有模型来源的“理想价”。

---

## 14. 66 位投资者 panel 如何处理

### 14.1 推荐 V1 策略

默认不让全部 66 位直接参与 ETF 评分。先完成确定性的 ETF 三层模型，再决定 panel 的产品价值。

原因：

- 多数现有规则引用个股财务和公司治理字段；
- 24 位 A 股游资对中长期 ETF 配置的适用性有限；
- 角色数量多不等于信号质量高；
- 先改 panel 会把核心数据模型问题掩盖成文案问题。

### 14.2 可选的 ETF 专属角色组

若保留 panel，建议改成少量 ETF 适配角色：

| 角色 | 关注点 |
|---|---|
| 资产配置者 | 宏观、相关性、组合位置 |
| 指数研究员 | 编制规则、样本空间、风格漂移 |
| ETF 产品专家 | 规模、费率、跟踪、流动性 |
| 价值配置者 | 穿透估值、盈利收益率、安全边际 |
| 趋势交易者 | 趋势、动量、回撤、资金流 |
| 风险经理 | 波动、集中度、尾部风险、适配性 |

### 14.3 复用现有 66 人时的硬规则

若产品明确要求保留 66 人：

1. 每位评委必须声明 ETF 适用性；
2. 不适用者返回 `skip`，不能给机械中性分；
3. 每位评委只读取 ETF feature schema；
4. 不得读取 ROE、管理层、DCF 等 ETF 不存在字段；
5. 游资派只在高流动性、交易型 ETF 场景参与；
6. panel 分数不得覆盖基础三层评分，只能作为独立观点层；
7. 报告必须展示 active/skip 数量。

---

## 15. 成分股分析的正确位置

现有 `lib/fund_holdings_runner.py` 不应删除。它应从 ETF 主流程降级为可选增强：

```text
ETF 原生报告
├── ETF 本体分析（默认，快速）
├── 完整持仓穿透计算（默认，规则/数据计算）
└── 成分股深度报告（可选，昂贵）
    ├── 前 3
    ├── 前 5
    ├── 前 10
    └── 用户指定成分
```

建议新增显式参数，而不是每次交互询问：

```bash
python run.py 510300.SH --no-browser
python run.py 510300.SH --constituent-depth top5 --no-browser
python run.py 510300.SH --constituent-depth none --no-browser
```

参数名称仅为建议，[待确认] 后才能实现。

聚合成分股结果时必须展示覆盖率：

```json
{
  "analyzed_constituents": 5,
  "analyzed_weight_pct": 18.4,
  "weighted_stock_score": 71.2,
  "coverage_warning": "仅覆盖 18.4% 权重，不代表整个 ETF"
}
```

不能把前五大成分股的平均分当作整个 ETF 的完整判断。

---

## 16. 报告结构建议

ETF 报告建议按用户决策顺序组织，而不是按 fetcher 顺序堆卡片。

### 16.1 首页摘要

- ETF 名称、代码、跟踪指数；
- `exposure_score`；
- `vehicle_score`；
- `timing_score`；
- 一句话建议；
- 数据日期与置信度；
- 关键风险标签。

### 16.2 底层暴露

- 指数/主题解释；
- 编制规则；
- 行业与风格；
- 前十大持仓；
- 集中度；
- 穿透估值和盈利质量；
- 趋势、回撤和周期位置。

### 16.3 ETF 载体质量

- 规模与份额变化；
- 成交额和价差；
- 费率；
- 跟踪误差/差异；
- NAV 和溢折价；
- 基金公司与产品历史。

### 16.4 同类产品比较

- 同指数 ETF 排名；
- 规模、费率、流动性、跟踪质量；
- 当前产品是否最优；
- 替换理由和切换成本。

### 16.5 风险与操作建议

- 最重要的 3–5 个风险；
- 适合/不适合人群；
- 建议持有周期；
- 分批方案或观察条件；
- 哪些事实会改变当前判断。

### 16.6 数据质量附录

- 每个维度 source；
- `as_of`；
- quality；
- data gaps；
- 计算公式版本；
- 未覆盖权重。

---

## 17. 分阶段实施路线

以下阶段应逐步确认，不要一次性重构整条股票管道。

### Phase 0：产品边界与数据可得性验证

目标：不写正式业务代码，先确认数据能否稳定获得。

任务：

- 确认 V1 仅支持 A 股被动股票 ETF；
- 选 5–10 只代表性 ETF fixture；
- 验证 profile、NAV、份额、持仓、指数、费率、行情和 peers 数据源；
- 记录字段、频率、历史深度和失败模式；
- 明确主要决策场景和评分偏好。

退出条件：

- 每个 V1 必需字段至少有一个主源；
- 关键字段有备源或明确降级策略；
- 数据日期和口径可追踪；
- 产品范围得到确认。

### Phase 1：证券画像和路由

目标：股票、ETF 和暂不支持资产能在采集前正确分流。

预计修改：

```text
lib/market_router.py 或新增 lib/security_profile.py
run.py
新增 tests/etf/test_profile.py
```

注意：这是根入口行为变化。实施前必须确认 CLI 兼容策略和异常类型。

退出条件：

- A 股股票仍进入原 pipeline；
- A 股被动股票 ETF 进入 ETF pipeline stub；
- LOF/基金/转债明确拒绝；
- 港美 ETF 不再误入股票 pipeline；
- 现有股票路由测试通过。

### Phase 2：ETF schema、cache 和 collector

目标：采集 ETF 原始数据，不评分、不渲染正式报告。

新增：

```text
lib/etf/schema.py
lib/etf/cache.py
lib/etf/providers/*
lib/etf/collect.py
```

退出条件：

- 能生成版本化 `uzi.etf.raw`；
- 每个维度有 source/as_of/quality/data_gaps；
- resume 可识别 schema 版本和 TTL；
- provider 错误不会污染其他维度；
- 无网络 fixture 测试通过。

### Phase 3：特征工程

目标：完成确定性指标，不涉及主观评分。

新增：

```text
lib/etf/features.py
```

优先实现：

- 收益、波动、最大回撤；
- tracking difference/error；
- 溢折价；
- 份额变化和估算流量；
- top10、HHI；
- 穿透估值和覆盖率；
- 同指数 peers 表。

退出条件：

- 所有公式有单元测试；
- 0、负值、缺失和日期错位边界覆盖；
- 组合 PE 处理亏损成分；
- 结果可重复。

### Phase 4：三层评分与综合判断

目标：生成 ETF 核心决策数据。

新增：

```text
lib/etf/score.py
lib/etf/synthesize.py
```

退出条件：

- exposure/vehicle/timing 分开；
- 缺失值不被当作 0 或中性；
- 分数与 confidence 分开；
- 每个判断能回溯具体事实；
- 阈值有配置入口或清晰常量定义。

### Phase 5：ETF 报告

目标：形成可读 HTML。

新增：

```text
lib/etf/report/*
```

可复用：

```text
lib/report/svg_primitives.py
现有 CSS/页面 shell 的纯视觉部分
```

退出条件：

- 页面不出现公司 ROE、管理层、DCF 等错误语义；
- 数据日期、质量和覆盖率可见；
- 同指数产品比较可见；
- 手机和桌面基本可读；
- HTML escape 和空字段处理有测试。

### Phase 6：成分股深挖集成

目标：把现有 `fund_holdings_runner` 作为可选功能接入 ETF 报告。

退出条件：

- 默认 ETF 分析不强制批跑股票；
- 用户明确指定才运行；
- 结果按权重聚合并展示覆盖率；
- 个股失败不会让 ETF 主报告失败；
- 汇总链接路径稳定。

### Phase 7：ETF 专属观点层

目标：在确定性模型稳定后，再考虑 ETF panel 或 agent 定性分析。

退出条件：

- 角色方法论已 ETF 化；
- 不适用角色能 skip；
- 观点层不篡改事实层；
- agent 输出 schema 有验证器；
- 报告明确区分规则评分与角色观点。

---

## 18. 推荐的首批测试样本

[待确认] 应选覆盖不同边界的样本，而不是只测一只大宽基：

```text
大规模宽基 ETF
小规模同指数 ETF
行业 ETF
高集中主题 ETF
Smart Beta ETF
近期成立 ETF
低流动性 ETF
存在多只同指数竞品的 ETF
基金份额显著变化的 ETF
存在溢折价异常的 ETF
```

每个 fixture 应保存：

```text
输入代码
预期资产类型
基准指数
数据日期
原始 provider 响应裁剪样本
标准化 raw
预期 features
预期关键分数区间
```

不要在单元测试里实时访问外部网络。外部 provider 用少量集成测试验证，计算层全部使用固定 fixture。

---

## 19. 测试策略

### 19.1 必须测试的核心逻辑

- 证券分类和 V1 支持边界；
- 日期与时区；
- NAV 溢折价；
- tracking difference/error；
- 最大回撤；
- HHI；
- 穿透 PE/PB/ROE；
- 覆盖率；
- 份额推导资金流；
- peers 分组；
- 缺失值和负值；
- score 聚合与 confidence；
- cache schema 版本；
- 股票 pipeline 无回归；
- ETF 报告 HTML escape。

### 19.2 外部集成测试

最小化真实网络测试，验证：

- provider 返回列名变化；
- 空表；
- 限流；
- 超时；
- 数据日期落后；
- 同一字段主备源冲突；
- 基金更名或指数变更。

### 19.3 当前 ETF 测试覆盖情况

现有相关测试主要位于：

```text
<repo>/skills/deep-analysis/scripts/tests/test_v3_4_0_fund_holdings.py
<repo>/skills/deep-analysis/scripts/tests/test_v3_4_3_mutual_fund_classification.py
<repo>/skills/deep-analysis/scripts/tests/test_v3_4_4_banner_ux.py
<repo>/skills/deep-analysis/scripts/tests/pipeline/test_fund_renderer.py
```

它们主要验证：

- ETF/LOF/开放式基金分类；
- 非交互环境取消；
- 用户确认后批跑持仓；
- 单只持仓失败时继续；
- 汇总 HTML 链接；
- 基金类型 banner。

它们不验证原生 ETF 数据模型、跟踪质量、溢折价、流动性、资金流、穿透估值或产品比较。

检查本文时曾尝试运行两个基金相关测试，但当前 `python3` 环境缺少 `pytest`，因此未执行成功；同一解释器也缺少 `akshare`。不要仅为阅读或文档任务擅自安装依赖。

---

## 20. 数据源设计原则

本文不固定具体 provider，因为外部接口会变化。实现时遵循：

1. provider 返回原始数据，标准化在 adapter 层完成；
2. 每个维度声明主源、备源和可选浏览器源；
3. 同一字段多源冲突时记录冲突，不静默覆盖；
4. 数据源失败返回 `Quality.ERROR`，不要返回伪造值；
5. 字段必须带日期和口径；
6. 指数成分和基金定期持仓要标明来源差异；
7. 二级市场成交额不是一级申赎净流入；
8. 基金净值收益和市场价格收益要分开；
9. 费率要区分管理费、托管费、销售服务费和总费率；
10. 外部 API 变化应限制在 provider adapter，不扩散到 score/report。

[问题] 当前 `fund_portfolio_hold_em` 同时承担基金持仓识别和数据来源角色。原生 ETF 管道至少要把“基金披露持仓”和“指数成分权重”作为两个独立数据集，必要时比较差异。

---

## 21. 静态数据流检查模板

每次修改 ETF 主链前，按项目规范检查：入口 → 核心逻辑 → 边界/异常 → 出口。

### 21.1 入口

- 输入能否规范化；
- 资产类型是否准确；
- 是否属于 V1 支持范围；
- depth/resume/报告参数是否传递；
- 是否会误入股票 pipeline。

### 21.2 核心逻辑

- collector 是否只采集；
- features 是否只做确定性计算；
- score 是否只读标准化 feature；
- synthesis 是否能回溯事实；
- renderer 是否只负责展示。

### 21.3 边界和异常

- 数据源返回空表；
- 列名变化；
- 持仓日期不是最新；
- 持仓权重和不等于 100%；
- 成分股停牌或退市；
- PE 为负；
- NAV/价格日期不一致；
- benchmark 缺失或变更；
- 同指数 peers 为空；
- ETF 上市时间不足一年；
- 小规模和低流动性；
- 非交易日；
- 港美 ETF 被识别但 V1 不支持。

### 21.4 出口

- cache schema 是否正确；
- 分数是否含 confidence；
- 报告是否显示 as_of 和 data gaps；
- 报告路径是否由根入口正确找到；
- 失败是否返回结构化错误；
- 股票流程是否无回归。

---

## 22. 未来 AI 修改时的硬约束

1. 不要删除或重写现有股票 pipeline 来“顺便统一”；
2. 不要让 ETF 进入 `stock_features.extract_features()`；
3. 不要对 ETF 运行公司 DCF/LBO/三表模型；
4. 不要复用同名字段表达不同含义；
5. 不要用缺失值填 0；
6. 不要把成交额称为资金净流入；
7. 不要把基金定期持仓当成实时指数成分而不标注日期；
8. 不要把前十大成分股分析结果等同整个 ETF；
9. 不要新增依赖，除非现有依赖和标准库确实无法满足，并先说明理由、影响和替代方案；
10. 不要在未确认 V1 边界前支持债券/商品/QDII/主动/杠杆 ETF；
11. 涉及根 CLI 路由、缓存位置、schema 或公共函数签名时，属于结构性改动，实施前先确认方案；
12. 修改后同步更新本文、`AGENTS.md`、`SKILL.md` 和用户文档中已经过时的描述；
13. 不要把“目标设计”写成“当前已支持”；
14. 数据和模型风险在主需求完成后单独报告，不要擅自扩展成额外功能。

---

## 23. 代码定位速查

### 23.1 想改 CLI 路由

先看：

```text
<repo>/run.py::main
<repo>/skills/deep-analysis/scripts/lib/pipeline/run.py::_preflight_guards
<repo>/skills/deep-analysis/scripts/lib/market_router.py::parse_ticker
<repo>/skills/deep-analysis/scripts/lib/market_router.py::classify_security_type
<repo>/skills/deep-analysis/scripts/lib/pipeline/preflight_helpers.py::_check_non_stock_security
```

### 23.2 想改 ETF 当前持仓批处理

先看：

```text
<repo>/skills/deep-analysis/scripts/lib/fund_holdings_runner.py::confirm_and_run_holdings
<repo>/skills/deep-analysis/scripts/lib/fund_holdings_runner.py::_generate_summary_html
<repo>/skills/deep-analysis/scripts/tests/test_v3_4_0_fund_holdings.py
```

### 23.3 想理解采集器规范

先看：

```text
<repo>/skills/deep-analysis/scripts/lib/pipeline/schema.py
<repo>/skills/deep-analysis/scripts/lib/pipeline/base_fetcher.py
<repo>/skills/deep-analysis/scripts/lib/pipeline/collect.py
<repo>/skills/deep-analysis/scripts/lib/pipeline/fetchers/registry.py
<repo>/skills/deep-analysis/scripts/tests/pipeline/test_schema.py
<repo>/skills/deep-analysis/scripts/tests/pipeline/test_base_fetcher.py
<repo>/skills/deep-analysis/scripts/tests/pipeline/test_collect.py
```

### 23.4 想理解股票评分为何不能复用

先看：

```text
<repo>/skills/deep-analysis/scripts/lib/stock_features.py::extract_features
<repo>/skills/deep-analysis/scripts/lib/pipeline/score_fns.py::score_dimensions
<repo>/skills/deep-analysis/scripts/lib/pipeline/score_fns.py::generate_panel
<repo>/skills/deep-analysis/scripts/compute_deep_methods.py
```

### 23.5 想改报告

先看：

```text
<repo>/skills/deep-analysis/scripts/assemble_report.py::assemble
<repo>/skills/deep-analysis/scripts/lib/report/svg_primitives.py
<repo>/skills/deep-analysis/scripts/lib/report/dim_viz.py
<repo>/skills/deep-analysis/scripts/lib/report/panel_cards.py
<repo>/skills/deep-analysis/scripts/lib/report/institutional.py
```

ETF 报告应新增 `lib/etf/report/`，只复用纯视觉部分。

### 23.6 想检查运行档位

先看：

```text
<repo>/skills/deep-analysis/scripts/lib/analysis_profile.py
<repo>/run.py 中 --depth 参数和 UZI_DEPTH 处理
```

ETF 是否沿用 lite/medium/deep 需要产品确认。推荐含义应是数据和模型深度，而不是简单减少 ETF 核心维度。

---

## 24. 实施前必须回答的问题

这些问题未确定前，只能做数据源验证和低风险 schema 原型，不能完成正式评分逻辑。

### 产品范围

1. V1 是否确定只做 A 股场内被动股票 ETF？
2. Smart Beta 是否算 V1？
3. 是否需要识别但拒绝港股/美股 ETF？
4. LOF 和开放式基金是否继续保留当前持仓批处理路径？

### 用户决策

5. 最重要的是配置、选品、择时还是持仓管理？
6. 报告需要给明确仓位建议吗？
7. 买入区间更偏估值、技术还是资产配置再平衡？
8. 是否需要同指数 ETF 自动替换建议？

### 评分偏好

9. 更重视低费率、流动性还是跟踪质量？
10. 对小规模 ETF 的最低规模阈值是什么？
11. 对主题集中度的容忍度如何？
12. 资金流是辅助指标还是核心信号？
13. 需要绝对分还是同类排名优先？

### 观点与报告

14. 是否保留 66 位投资者 panel？
15. 若保留，是否接受多数角色 `skip`？
16. 成分股深度分析默认关闭、前 3、前 5 还是前 10？
17. 是否需要输出社交分享卡片？
18. 是否需要远程报告链接保持与股票一致？

### 数据和运行

19. 可接受哪些外部数据源和 API key？
20. 是否要求纯免费源运行？
21. 报告允许多长运行时间？
22. 是否需要历史回测验证评分有效性？

---

## 25. 推荐的第一个可执行改动包

在产品问题确认后，第一个实现 PR 建议只做：

```text
1. 新增 SecurityProfile 数据结构
2. 正确识别 A 股 ETF / 股票 / 暂不支持资产
3. run.py 按 asset_type 分流
4. 新增 run_etf_pipeline stub
5. stub 只输出结构化“ETF 原生管道尚未完成”结果
6. 补齐路由测试
7. 确保股票全量测试不回归
```

不要在第一个 PR 同时加入：

- 全部 ETF 数据源；
- 新评分模型；
- 新 HTML 报告；
- 66 人 panel 改造；
- 成分股聚合；
- 港美 ETF 支持。

这样可以先建立正确的架构分界，避免后续数据与模型继续堆在 `run.py` 或 `preflight_helpers.py`。

---

## 26. 验收标准草案

原生 ETF V1 完成时，至少满足：

- [ ] 输入支持范围内 ETF 时不再回退 legacy 持仓批处理作为主路径；
- [ ] 输入股票时行为和报告无回归；
- [ ] 港美 ETF 不会误入个股评分；
- [ ] 报告显式展示跟踪指数和 ETF 类型；
- [ ] 报告包含 exposure/vehicle/timing 三个分数；
- [ ] 报告包含 NAV/溢折价、流动性、跟踪质量、费率、规模/份额、持仓集中度、穿透估值和 peers；
- [ ] 所有关键数据带 `as_of` 和 source；
- [ ] 缺失数据降低 confidence，而不是填 0 或中性分；
- [ ] 穿透指标展示覆盖权重；
- [ ] 同指数产品比较优先于泛主题比较；
- [ ] 成分股深挖默认可关闭，失败不阻断 ETF 主报告；
- [ ] cache 有独立命名空间和 schema version；
- [ ] 核心公式有单元测试；
- [ ] 外部 provider 有最小集成测试；
- [ ] HTML 无个股专属错误文案；
- [ ] `AGENTS.md`、`SKILL.md` 和 README 已同步更新。

---

## 27. 当前技术债务清单：与 ETF 改造相关但不要混做

| 问题 | 影响 | 建议处理时机 |
|---|---|---|
| 运行时 66 位，部分文案写 50/51 | 产品描述不一致 | 独立小 PR |
| “22 维”与真实 key 数量/编号不一致 | schema 和文档理解困难 | ETF 维度不要复制；股票侧独立治理 |
| `run.py` 中基金处理分支重复 | 路由维护成本高 | SecurityProfile 路由落地时评估 |
| pipeline 仍依赖 legacy stage2 | ETF 渲染不宜继续叠加 | ETF 建独立 renderer，不必先重构股票 |
| `fund_portfolio_hold_em` 单源 | 持仓稳定性不足 | ETF collector 阶段解决 |
| 最新季度使用 `iloc[0]` | 可能拿到旧持仓 | 当前 runner 的局部 bug 可独立修复 |
| 基金汇总只做链接 | 无组合聚合能力 | Phase 6 处理 |
| 港美 ETF 可能误入股票链路 | 输出语义错误 | Phase 1 优先解决 |
| 当前解释器缺 pytest/akshare | 无法本机验证相关测试 | 实施前确认 Python 环境，不擅自安装 |

---

## 28. 最终架构目标

```mermaid
flowchart LR
    CLI["run.py"] --> RESOLVE["resolve_security"]

    RESOLVE --> STOCK["StockPipeline"]
    RESOLVE --> ETF["ETFPipeline"]
    RESOLVE --> UNSUPPORTED["Unsupported asset response"]

    STOCK --> SCOLLECT["stock collect"]
    SCOLLECT --> SFEATURE["stock features"]
    SFEATURE --> SSCORE["stock score + panel"]
    SSCORE --> SREPORT["stock report"]

    ETF --> EPROFILE["ETF profile"]
    EPROFILE --> ECOLLECT["ETF collect"]
    ECOLLECT --> EFEATURE["ETF features"]
    EFEATURE --> ESCORE["exposure + vehicle + timing"]
    ESCORE --> ESYN["ETF synthesis"]
    ESYN --> EREPORT["ETF report"]

    ESYN --> DRILL["optional constituent drill-down"]
    DRILL --> STOCK

    SHARED["Shared infra: network/cache/quality/providers/SVG"] --> SCOLLECT
    SHARED --> ECOLLECT
```

最重要的边界是：

```text
共享基础设施
≠ 共享业务模型
```

股票分析回答“公司值不值得投资”；ETF 分析回答“暴露是否值得配置、产品是否值得选择、时点是否合适”。只要这个边界保持清晰，后续扩展债券 ETF、商品 ETF 或跨境 ETF 时才不会再次推倒重来。

---

## 29. 本文维护要求

发生下面任一变化时必须更新本文：

- ETF 原生 pipeline 建立；
- 路由逻辑变化；
- V1 支持范围变化；
- ETF schema 字段或版本变化；
- 评分权重或阈值变化；
- 新增/替换 ETF provider；
- cache 或报告路径变化；
- 成分股 drill-down 行为变化；
- panel 是否保留的产品决策确定；
- 本文列出的技术债务已经修复。

更新时修改顶部检查日期、Git HEAD 和项目版本，并把已落地的“目标设计”移动到“现状”，避免未来 AI 把历史方案重复实现。
