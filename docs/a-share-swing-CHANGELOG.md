# A 股波段改造记录 · a-share-swing-2-4w

> 分支：`a-share-swing-2-4w` · 基线：main `baf650d` · 日期：2026-12-01
> 目标：只留适合 2-4 周波段的评审团，A 股专用，仓位有体现。
> 规则：以后每次改动先出方案、等用户同意再改，并记在这里。

## 2026-12-01 · 晚间：数据源按比例分流实施记录（用户已点头，一步到位改完，未提交）

- 实施范围：只改分流相关的文件与测试，未动 `lib/a_share_swing.py` 的评审团与仓位规则，未动跑分逻辑。缓存 TTL 未改（`fetch_basic` 60 秒、妙想 30 分钟）。
- `lib/data_source_registry.py`：新增 `DimRoute` + `DIM_ROUTES`（22 维 + similar_stocks，主源/备用源/每票预算/限流通道/是否依赖行业字段）与查询接口 `route_for()` / `lane_for()`；新增通道常量 `LANE_LIMITS`（妙想 2、雪球 3、push2 2）、`LANE_MIN_INTERVAL_SEC`（push2 2.0 秒）、`LANE_JITTER_SEC`（0.5 秒）、`CIRCUIT_BREAKER_TRIP_STREAK`（2 次）、`PE_PB_MISMATCH_THRESHOLD`（10%）。只做记录和查询，未动现有 `SOURCES` / tier 结构。
- `lib/pipeline/process_runner.py`：`ProcessJob` 新增 `lane` 字段；`run_process_jobs` 新增 `lane_limits` / `lane_min_interval_sec` / `lane_jitter_sec` 参数（全默认不限流，老调用不受影响，legacy 路径照常）。启动时同时守串行组与通道并发上限、通道最小启动间隔（间隔 + 0–0.5 秒随机抖动）；补了“待启动 job 全被间隔挡住时主循环空转”的 guard（老代码会在 `min()` 空序列处抛错）。`max_workers=6` 未改，mini_racer 串行组未动。
- `lib/pipeline/collect.py`：wave 1/2/3 的 job 按路由表标 `lane` 并传通道限流参数；新增进程级熔断器（只计 error/超时为失败，missing 是中性不计；成功清零；连续失败 2 次熔断，写环境变量 `UZI_LANE_<LANE>_DEGRADED=1`，子进程继承后跳主源走备用链；下次运行即新进程恢复）；新增每源统计（调用数/成功/失败/中性/成功率/平均耗时/是否熔断），每次 `collect()` 结束打印并追加写 `.cache/_global/source_stats.json`（只写统计数字，不写业务数据，保留最近 20 次运行，写失败不阻塞采集）。
- `lib/data_sources.py`（`_fetch_basic_a`）：瀑布链原样保留。熔断标记生效时跳过对应主源步骤（妙想/雪球/push2 各一段，记 `_mx_degraded` / `_xq_degraded` / `_push2_degraded` 标记）；新增 `_pe_pb_mismatch()` / `_apply_pe_pb_check()`：在妙想步与雪球步各记下 PE/PB，三个返回点前比较，相对差值超 10% 时记 `_pe_pb_mismatch` 字段（只标记，不改数值、不阻塞；任一值为 None/0/负数时跳过比较）。另补热榜前十行业进 `_STOCK_INDUSTRY_MAP`（雪球 ind_name 2026-12-01 实测：科蓝/拓维 软件开发，九阳 小家电，长虹 黑色家电，全筑/金螳螂 建筑装饰，常山/华胜/证通/真视通 IT服务）。
- `fetch_moat.py`：先探一次（intangible 查询），搜索整体失效（有效结果 0 条）时直接返回 `_skipped: search_unavailable`（`fallback: True`），不再跑剩下 4 个查询；搜索正常时行为不变。
- 测试：新增 `tests/test_source_routing.py` 10 个测试（路由覆盖 23 维、通道常量、熔断 2 次触发/成功清零/missing 中性、统计汇总、结果归类、PE/PB 校验 7 种情形、护城河搜索死时跳过、通道限流与间隔实测）。`py_compile` 全部通过；`test_a_share_swing.py` 6/6 PASS；`test_source_routing.py` 10/10 PASS。
- 冒烟：`fetch_basic(002081.SZ)`（已 source xq.env + mx.env，强制刷新）：名字 金螳螂、行业 建筑装饰、现价 5.41、PE 36.764、PB 1.048，雪球/妙想均无报错，`_pe_pb_mismatch` 为空（两源差值 <10%）。另测熔断路径（`UZI_LANE_XUEQIU_DEGRADED=1`）：雪球两步跳过（有标记），经 push2/腾讯/新浪兜底仍返回现价 5.41、PE 36.76、PB 1.05，行业由新增的映射表补为建筑装饰。
- 与方案的出入（实测代码后修正，方案原文不动）：
  - 6_research 方案表写“主 搜索”，实测代码主源是 akshare 东财研报 + cninfo 兜底，根本不走 ddgs，故路由按代码实情登记，“搜索失效跳过”不适用于该维；本轮未改 `fetch_research.py`。
  - 熔断跳主源只在 `fetch_basic` 瀑布链里落地（该维是唯一同时扇出三通道的维）；其余维的熔断只记统计与日志，走各自内部 fallback 链，未做逐维重路由。
  - search 通道未设并发上限（方案未给定）；妙想快照实测不带行业字段，故热榜行业靠映射表兜底。
  - 19 维实盘比赛（cubes）本机仍为 0（301 跳转），与 token 无关，未变。
- 状态：主代理复核通过（`py_compile` 全过；`test_a_share_swing.py` 6/6、`test_source_routing.py` 10/10；`fetch_basic(002081.SZ)` 正常与熔断两路冒烟均通过，熔断路用 `STOCK_NO_CACHE=1` 绕过 60 秒缓存后确认雪球跳过且兜底返回现价 5.41、PE 36.76、行业建筑装饰），已提交推送。

## 2026-12-01 · 晚间：数据源按比例分流方案（用户已同意切法，待确认本方案后实施）

- 背景：当前取数是瀑布式，一个一个试、前面通了后面不跑，实际等于全压在一个口子上（雪球通了之后 0_basic 全走雪球，妙想通了之后估值分位全走妙想）。任一口子被限流或改规则就是整批挂。
- 原则：按维度分流，不按票轮换；每个维度定主源 + 备用源；单源失败不杀整票；关键字段定权威源，其他源只做交叉校验。
- 路由表（主源 / 备用源 / 每票预算）：
  - 0_basic 名字/行业/现价/PE/PB：主 雪球 basic_info_xq + spot_xq（token）/ 备 妙想 snapshot → 东财 push2 → 腾讯/新浪；预算 雪球 2 次 + 妙想 1 次
  - 1_financials 财报三表：主 妙想 / 备 新浪财经 + 东财 F10；预算 妙想 2 次
  - 2_kline K 线：主 东财 push2 / akshare / 备 腾讯 qt；预算 2 次
  - 3_macro 宏观：主 搜索/统计局（低频，可缓存一天）/ 备 妙想；预算 1 次
  - 4_peers 同业对标：主 akshare 板块 / 备 妙想；依赖 0_basic 的行业字段
  - 5_chain 上下游：主 搜索 / 备 妙想；依赖行业字段
  - 6_fund_holders 基金持仓：主 akshare / 备 东财；预算 1 次
  - 6_research 券商研报：主 搜索 / 备 妙想；本机搜索失效时标跳过、不重试
  - 7_industry 行业：主 雪球行业 + 搜索 / 备 妙想；依赖行业字段
  - 8_materials 原材料：主 搜索 / 备 妙想；依赖行业字段
  - 9_futures 期货：主 搜索 / 备 妙想；依赖行业字段
  - 10_valuation 估值分位：主 妙想（唯一稳定源）/ 备 百度估值历史序列；预算 妙想 4 次（PE/PB 各 2 问）
  - 11_governance 治理：主 akshare / cninfo / 备 搜索；预算 1 次
  - 12_capital_flow 资金流：主 东财北向 + akshare 两融 / 备 腾讯；预算 2 次
  - 13_policy 政策：主 搜索/官方站 / 备 妙想；依赖行业字段
  - 14_moat 护城河：主 搜索；本机搜索失效时标跳过、不重试
  - 15_events 事件：主 cninfo + 东财 / 备 雪球；预算 2 次
  - 16_lhb 龙虎榜：主 akshare 龙虎榜 / 备 东财；预算 2 次
  - 17_sentiment 舆情：主 雪球 / 备 搜索；预算 1 次
  - 18_trap 杀猪盘：主 搜索 + 规则 / 备 妙想；搜索失效时只跑规则部分
  - 19_contests 实盘比赛：主 雪球 cubes（token Cookie）/ 备 淘股吧；本机 301 跳转时标跳过
  - similar_stocks 相似股：主 akshare / 备 妙想；预算 1 次
- 占比目标（按单次 10 只刷新总调用计）：妙想 25–30%，雪球约 30%，东财 push2 / akshare 约 25%，腾讯/新浪/百度约 15%。妙想配额最金贵，只干别人干不了的（分位、财务、研报），不拿它当行情口。
- 并发与配额：pipeline 现为 wave 2 最高 6 并发，改为按源限流——妙想同发 ≤2、雪球 ≤3、push2 ≤2 且每次间隔 ≥2 秒带抖动；单次刷新给每个源设调用预算，超了就停，不硬冲。
- 熔断：某源连续失败 2 次即自动降级，后续票直接走备用链，不再撞它；下次刷新再恢复。失败只记 `_xxx_err`，不阻塞整票打分。
- 权威字段与校验：现价认雪球，估值认妙想；PE/PB 两源都有时差值超过 10% 标出来，不按它下单，等人工确认。
- 缓存复用：10 只一次刷新里同一份数据只取一次——`fetch_basic` 60 秒缓存、妙想 30 分钟缓存；跑批前先清掉过期失败缓存（今晚茅台 114 就是 30 分钟失败缓存没清的问题）。
- 实施步骤（待用户点头后做）：路由表写进 `lib/data_source_registry.py`；`lib/pipeline/collect.py` 加按源信号量 + 熔断器 + 单次运行统计日志（每源调用数/成功率/耗时）；`fetch_basic` 的瀑布链保留作备用，不删。
- 未知数：妙想免费 key 的日配额官方没写死，以头几次运行的统计日志为准再调占比；雪球 token 有效期约 30 天，过期需重取。

## 2026-12-01 · 晚间：雪球 token 接入，修复行业/实时行情缺失（用户已给 token）

- 根因：雪球匿名访问被封，akshare 的 `stock_individual_basic_info_xq` / `stock_individual_spot_xq` 匿名调返回 400016，导致 10 只全缺所属行业，并连锁拖垮行业增速、同业、上下游等维度。
- 改动：`lib/data_sources.py` 的 `fetch_basic` 在调这两个函数时传入 `token=os.environ.get("XUEQIU_TOKEN")`（无 token 时保持原匿名行为）；`fetch_contests.py` 的雪球 cubes 请求在有 token 时加 `Cookie: xq_a_token=...` 请求头。
- Token 存放在 `~/.uzi-skill/xq.env`（`XUEQIU_TOKEN`，600 权限，仓库外）；另按 UZI Playwright 格式写了 `~/.uzi-skill/playwright-xueqiu/cookies.json`（`_has_valid_cookies()` 验证通过）。Token 值不进仓库、不进记忆、不贴聊天。
- 验证：`fetch_basic` 实测 002081 行业=建筑装饰、000158 行业=IT服务，现价正常，`_xq_basic_err` / `_xq_spot_err` 均为空。19 维实盘比赛（cubes）本机仍为 0——该接口在本机网络返回 301 跳转，非 token 问题，待后续在可用网络或用户浏览器里再核。
- 注意：MX key（新平台 mxapi.eastmoney.com）与 UZI `lib/mx_api.py` 的老端点 `mkapi2.dfcfs.com` 不兼容（老端点报 114 密钥不存在），估值分位仍待另修；MCP 端点本身已验证可用。

## 2026-12-01 · 晚间：热榜驱动选股 + 持仓上限 3 只（用户已确认）

- 规则（用户 2026-12-01 晚间确认写入）：“2026-12-01：选股改为热榜驱动——雪球/东方财富热榜前十为候选池，22人波段面板打分决定买/卖/止损；同时持仓上限3只；不预先承诺买入特定股票；一字板不追，等开板分歧回封。”
- “三只”是最多同时拿 3 只，不是必须买满 3 只；买不买、买哪只，由面板对热榜前十逐只打分再定。
- 代码同步改动：`a_share_swing.py` 的 `MAX_HOLDINGS` 由 5 改为 3（`position_for_score` 返回的 `max_holdings` 同步为 3）。CHANGELOG 前文“同时最多 3-5 只”同步改为最多 3 只。
- 候选池口径（用户 2026-12-01 19:33 定）：以东方财富热榜前十为准。取当天几点钟的榜尚未定，留待后续确认。
- GameTrader：用户 2026-12-01 晚间确认 key 能交易（此前未确认，只读 key 下单会报 403）。确认前未下任何单；下单仍以面板打分 + 用户通知为准。
- 备注：2026-12-01 晚间面板打底跑（热榜前十，lite）已出 5 只：九阳 67.8 分唯一过 65 分线但按 100 股一手算 0 股买不进；常山北明 42.4 分被面板否决。详见当晚汇报，分数以面板输出为准。

## 2026-12-01 · 第一批：22 人波段评审团 + 统一仓位

### 改了什么
- 新增 `skills/deep-analysis/scripts/lib/a_share_swing.py`：22 人名单、入场确认 / 否决名单、统一仓位计算、GameTrader 下单格式。
- 新增 `skills/deep-analysis/scripts/tests/test_a_share_swing.py`：6 个测试，覆盖名单 22 人、A 股唯一市场、仓位分档、100 股整数、止损止盈。
- 新增 `run.py --swing`：设置 `UZI_SWING=1`，每日筛选强制 `--markets A`。
- `lib/pipeline/score_fns.py generate_panel()`：`UZI_SWING=1` 时只用 22 人投票，其余评委不计入共识。
- `skills/deep-analysis/scripts/screen.py`：每日筛选在 swing 模式下只跑 A 股。

### 评审团：66 人 → 22 人投票
- 留 D 技术 4 人：利弗莫尔、米内尔维尼、达瓦斯、江恩（江恩降权 0.5，只看时间窗口）
- 留 F 波段 9 人：章盟主、孙哥、方新侠、交易猿、毛老板、作手新一、陈小群、小鳄鱼、股海贼王（只格局模式，T+1 接力模式不用）
- 留 B 2 人：欧奈尔、林奇（只 fast-grower）
- 留 C 2 人：索罗斯、德鲁肯米勒
- 留 E 2 人：冯柳、谢治宇
- 留 G 2 人：大卫·肖、阿斯尼斯（只取动量因子）
- 留 I 1 人：Serenity（需 A 股化：算力 / 半导体 / 光模块供应链瓶颈，不再盯美股 InP）
- 入场确认、不投票：赵老哥、北京炒家、六一中路、宁波桑田路、流沙河、瑞鹤仙
- 否决 / 反向、不投票：佛山无影脚、拉萨天团、Burry、Chanos
- 门禁、不投票：霍华德·马克斯、邓晓峰、黄仁勋
- 删（本分支不投票）：A 组 6 人全删；B 组其余 8 人；C 组达里奥、罗伯逊；E 组其余 5 人；G 组西蒙斯、索普（索普改成凯利仓位计算器）；H 组塞勒直接删，马斯克、奥特曼不投票；F 组其余一日游 / 区域帮派降级为席位确认。

### 为什么没直接删 66 人代码
- 直接删会破坏 1047 项离线测试和上游同步，改动面太大。
- 本分支用运行时 gating：`UZI_SWING=1` 时只算 22 人，原 66 人代码保留在仓库里，不参与波段共识。

### 仓位：覆盖各评委自己的说法
- 原项目 `investor_profile.py` 里仓位互相打架：巴菲特前 5 大 70%+、股海贼王第一重仓约 50%、格雷厄姆单票上限 5%、西蒙斯单票 <0.5%，不能直接平均。
- 本分支统一规则（模拟账户 10,000 元为例）：
  - 总分 ≥80：总仓位 70-80%，单只最多 40%（4,000 元）
  - 总分 65-79：总仓位 40-60%，单只 20-30%
  - 总分 50-64：只试探 20-30%，单只 10%
  - 总分 <50：空仓
  - 同时最多 3 只，同一题材合计 ≤50%
  - 分批：初仓 1/3，突破确认加 1/3，回踩不破再加 1/3
  - 止损：单笔亏总资金 2%，或股价 -7-8%、破 20 日线
  - 止盈：+15% 减一半，+25% 再减一部分
  - 时间止损：10 个交易日不涨就走，14-28 天到期无趋势就走

### A 股专用
- 市场只 A：`--markets A`，不再跑 H / U；删 yfinance、全球同行、港股 / 美股 K 线（本批只改筛选入口，fetcher 全量删除待后续方案）。
- 硬门槛（待接 gate）：ST / 退市、连续一字板、涨跌停 10% / 20% / 30% 分板块、T+1 当天不能卖、100 股倍数。

### 测试
- `tests/test_a_share_swing.py` 6 个测试本地手动跑通（本机无 pytest，用 importlib 直接跑了 6 个 test_ 函数，全部 PASS；`position_for_score(85, 10000, 10.0)` = 400 股 / 4,000 元 / 止损 9.3）。
- 全量离线测试未在本批重跑，原因：本批只加新模块 + 一个 env gating，generate_panel 的默认路径（UZI_SWING 未设置时）未改行为。

## 待办（需另出方案，等同意再改）
- Serenity A 股化：把美股 InP / AXTI 规则改成 A 股供应链瓶颈清单。
- DCF / LBO / Comps 等长线机构方法删除或降级，只留催化剂、龙虎榜、杀猪盘。
- 22 维里财报 / 估值 / 护城河从主分降成门禁。
- `investor-cards.json` 只有 51 人、`personas/*.yaml` 只有 51 个，与 66 人不同步；group-h 无 reference 文件。
