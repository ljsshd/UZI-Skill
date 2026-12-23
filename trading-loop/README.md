# trading-loop · A 股模拟交易循环脚本

本目录是交易循环驱动脚本的版本库副本，2026-12-23 纳入本仓库（ljsshd/UZI-Skill，分支 a-share-swing-2-4w）管理。

## 与仓库根的关系

- 仓库根 `skills/deep-analysis/` 是 UZI 评分引擎（22 人评审团打分）。
- 本目录是驱动层：筛选候选、调用 UZI 打分、按规则在妙想 MX 模拟账户下单、止损/目标监控、复盘留痕。
- 线上运行目录仍是 Muse 机器上的 `~/workspace/uzi-swing-top10/`（cron 直接跑那里）；本目录是其脚本的 git 镜像。改脚本后两处同步并及时提交推送，提交描述说清改了什么、为什么。

## 主要入口

- `screen_intraday.py`：14:31 用 14:30 数据筛选（首日上涨、涨幅 3–9.9%、10 分钟 MA5 拐头，前 10）。
- `afternoon_hybrid.py`：下午主流程，UZI 打分后 14:53 统一窗口买入 >65 分（最多 3 只），含订单确认与留痕。
- `watch_stops_mx.py`：5 分钟止损/目标监控与兜底强平。
- `review.py`：15:45 收盘复盘；`score60_ledger.py`：60 分以上胜率账本（只记录）。
- `medium_compare.py`：16:30 中深度复评对照（不下单）；`hot_shadow.py`：热榜影子记录。
- `test_*_sandbox.py`：沙箱测试（买入确认、卖出确认、迟到保护、最低 1 手等）。
- `run_*.sh` 多为早期热榜版入口，部分已退役，见各文件头注释。

## 凭据

脚本只从仓库外的 env 文件读凭据（`~/.uzi-skill/mx.env` 的 `MX_APIKEY`、`~/.uzi-skill/xq.env` 的 `XUEQIU_TOKEN`，均为 600 权限），仓库内不含任何密钥/token。行情缓存、日志、状态数据不入仓库。
