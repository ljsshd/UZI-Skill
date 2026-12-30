# 前端只读看板与 Go 托管设计

- 状态：实施中
- 日期：2026-12-30
- 范围：`ledger/web/`（Vue 3 + Vite + TypeScript）、`ledger/internal/webui/`（go:embed 托管）、`ledger/internal/api/server.go` 的最小挂载

## 目的

为台账提供单页、只读的可视化看板，覆盖汇总卡片、候选、持仓、缺口、审计五个区块；前端构建产物通过 Go `embed` 内嵌到 `ledger-server`，由同一个 HTTP 服务托管，无需额外静态服务器或 CORS 配置。前端不提供任何交易、下单、写库按钮，仅消费查询 API。

## 接口

### 查询 API（只读，后端并行实现）

| 路径 | 说明 |
| --- | --- |
| `GET /api/v1/dashboard` | 含 `as_of` 与 `summary` 对象（键名未定） |
| `GET /api/v1/candidates?date=&band=` | 候选列表；`band` 取值 `>65`、`60-65`、`<60`、`unscored`（空为全部） |
| `GET /api/v1/positions` | 持仓列表 |
| `GET /api/v1/gaps` | 结算缺口列表 |
| `GET /api/v1/audits` | 审计日志列表 |

- 鉴权：`Authorization: Bearer <token>`。
- 金额 / 分数：一律十进制字符串；前端仅做字符串展示，禁止 `Number()` / `parseFloat()` 参与运算或格式化。
- 响应容错：
  - 列表接口既接受裸数组，也接受 `{candidates:[...]}` / `{positions:[...]}` / `{gaps:[...]}` / `{audits:[...]}` 包裹（`api.ts#extractList` 同时兼容 `items` / `data`）。
  - 已知字段缺失显示 `—`（`text()` / `isMissing()`），未知字段忽略但不导致崩溃；对象值安全 `JSON.stringify` 展示。
  - `dashboard.summary` 已知键给中文标签，未知键原样显示键名与字符串值；另展示 `as_of` 为「数据截至」。

### 前端 API 客户端（`src/api.ts`）

- `API_PATHS`：上述五个相对路径常量。
- `apiGet(path, token)`：`fetch`（`cache: 'no-store'`），错误分类为 `unauthorized`（401）、`unavailable`（503）、`network`（fetch 抛错 / 超时）、`http`（其他非 2xx、非法 JSON）。
- 解析错误响应体中的 `error` / `message` 字段（容错非 JSON）。
- 导出 `extractList`、`isMissing`、`text` 供 `App.vue` 复用。
- 开发代理：`vite.config.ts` 将 `/api` 代理到 `http://127.0.0.1:18080`。

### Go 静态托管（`internal/webui`）

- `Handler() http.Handler`：基于 `//go:embed all:dist` 的嵌入文件系统；核心逻辑拆为可测的 `handler(fsys fs.FS)`。
- 无 `dist/index.html`：返回状态 200 的占位 HTML，提示前端未构建并给出构建命令。
- `/api` 或 `/api/` 前缀：一律 JSON 404 `{"error":"not_found"}`（不落 SPA）。
- 有 `index.html` 时：
  - 静态文件按路径直接提供；
  - 仅非 `/api/` 的 GET 且无扩展名路径回退 `index.html`；
  - 带扩展名的缺失文件返回真实 404；
  - 非 GET / HEAD 返回 405；
  - `index.html` 与普通文件 `Cache-Control: no-cache`；`assets/` 下带内容哈希文件 `public, max-age=31536000, immutable`。
- `internal/api/server.go` 仅两处最小改动：import `ledger/internal/webui`；`r.NoRoute(gin.WrapH(webui.Handler()))`。

## 数据

### 页面区块与字段

- 顶部：token 输入（存 `sessionStorage`，键 `ledger_api_token`，可清除）、刷新按钮。
- 汇总卡片区：`as_of` + `summary` 键值卡片（已知键中文标签，未知键原样显示）。
- 候选表：日期输入 + band 下拉（全部 / `>65` / `60-65` / `<60` / `unscored`）；列参考 `date, code, name, score, coverage, band, buy_price, stop, target`（多余字段如 `status` 忽略不崩）。
- 持仓表：`code, name, entry_date, expected_exit_date, shares, buy_price, stop, target, status, unrealized_pnl`。
- 缺口表：`code, entry_date, expected_exit_date, received_price_date, reason, status, created_at`；明确标注缺口 / 未结算，不渲染为已结算。
- 审计表：`id, created_at, kind, summary, detail`。

### 构建与嵌入产物

- `package.json` 依赖锁精确版本（无 `^` / `~`），`engines.node >= 20`，已生成 `package-lock.json`。
- scripts：`dev`、`build`（`vue-tsc --noEmit && vite build`）、`preview`、`build:embed`（构建后用 `scripts/copy-dist.mjs` 跨平台复制 `web/dist` 到 `internal/webui/dist`，清理旧文件并保留 `.gitkeep`）。
- `internal/webui/dist/.gitkeep` 占位保证无构建产物时 `go build ./...` 通过；`ledger/.gitignore` 忽略 `web/node_modules/`、`web/dist/`、`internal/webui/dist/*` 并保留 `.gitkeep`。

## 校验

- 依赖精确版本：`package.json` 中无 `^` / `~`。
- 只读约束：`web/src/` 无交易 / 写接口调用与按钮；`grep -rnE "Number\(|parseFloat\("` 无实际调用。
- 类型检查随 `npm run build` 执行（`vue-tsc --noEmit`）。
- Go 单测 `webui_test.go` 覆盖：占位页、`/api/` JSON 404（有/无 dist）、静态文件与缓存头、SPA 回退、缺失带扩展名文件 404、非 GET 405、嵌入 `Handler()` 冒烟。
- `go test ./internal/api/...` 确认挂载未破坏既有路由。
- 验收命令：
  - `cd ledger/web && npm install && npm run build`
  - `cd ledger/web && npm run build:embed`（需要内嵌真实前端时）
  - `cd ledger && go build ./... && go test ./internal/webui/... ./internal/api/...`

## 非目标

- 不引入 `vue-router`，单页分区块即可。
- 不提供任何写 / 交易 / 结算提交 UI（写 API 由 UZI 薄客户端使用）。
- 不修改交易规则，不改后端查询 DTO 契约。
- 不修改 `ledger/docs/design/README.md`（索引由后端路维护）。
- 不把 `internal/webui/dist` 的构建产物提交进仓库（仅 `.gitkeep`）。

## 失败处理

- 状态明确区分（每区块独立展示，不共用覆盖）：未填 token、401 未授权、503 数据库未配置或不可用、网络错误、HTTP 错误、加载中、空数据。
- 缺口 / 未结算数据始终按未结算展示，不因空数据或错误被误标为已结算。
- 列表响应缺字段显示 `—`；多字段忽略；非数组 / 非对象元素被包装为 `{value: ...}` 展示，不崩。
- 后端不可用时前端仅显示错误状态，不重试写入、不改变本地状态。
- 后端未构建前端时占位页返回 200，不影响 `/api/v1/*` 正常工作。
- 未匹配的 `/api/` 路径返回 JSON 404，避免被 SPA 回退成 HTML 导致客户端 JSON 解析困惑。

## 变更记录

- 2026-12-30（实施中）：新增只读前端看板、API 客户端与 Go `webui` 嵌入托管；`server.go` 增加 `NoRoute` 挂载；补充单测与构建脚本。
- 2026-12-31 验收修正：对齐后端真实 DTO（dashboard 扁平字段、positions opened_date/quantity/avg_cost、audits file_sha256/calendar_id/report、列表 {items,count}）；entry_confirm 契约 {code,name,entry_date,quantity,price,confirmed:true}，未确认入队即拒。
