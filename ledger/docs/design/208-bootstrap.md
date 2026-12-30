# Bootstrap / VM 恢复脚本设计

- 状态：实施中
- 日期：2026-12-30
- 文件：`ledger/deploy/bootstrap.sh`

## 目的

在 VM 更换或重装后，按明确、可审计的路径把 ledger 运行环境接回：默认复用旧 `pgdata`，或显式从备份归档恢复，或显式初始化空账；任何情况不明时停住报错，**绝不悄悄 initdb 开空账**。同时只报告工具链状态（不自动下载），安装 deploy 脚本与 systemd units，生成 env 占位模板。

## 接口

- 用法：`sudo ./bootstrap.sh [--start] [--restore <archive>] [--init-empty]`，或 `./bootstrap.sh --help`。
- 参数：
  - 默认（无模式参数）：`reuse`——校验并接回既有 `pgdata`。
  - `--restore <archive>`：校验归档（如存在 `<archive>.sha256` 则 `sha256sum -c`，并 `pg_restore -l`），要求目标 `pgdata` 为空目录，`initdb` 新建集群后启动临时 socket-only postgres，`createdb ledger` 并 `pg_restore` 恢复到 `ledger` 库，最后停止临时服务并清理 socket。
  - `--init-empty`：明确才允许 `initdb` 空集群；拒绝非空 `pgdata`；建库/迁移仍需后续显式执行。
  - `--restore` / `--init-empty` 互斥；同时给出报错退出。
  - `--start`：校验通过后启动服务（默认只 enable 不 start）。
- 可覆盖环境变量：`LEDGER_PG_ROOT`（默认 `$HOME/workspace/tools/pg/dist`）、`LEDGER_RUNTIME_ROOT`（默认 `$HOME/workspace/ledger-runtime`）、`LEDGER_PGDATA`、`BACKUP_DIR`、`SYSTEMD_DIR`（默认 `/etc/systemd/system`）。
- 权限：默认写入 `/etc/systemd/system` 时需要 root；`SYSTEMD_DIR` 非 `/etc/systemd/system` 时放宽（测试/演练用）。

### 步骤与行为

1. **工具链检查（只报告不下载）**：检查 `go`、`node`、`npm`、`python3`、`setpriv`、`flock`、`sha256sum`，以及便携 PG 二进制 `postgres`、`initdb`、`pg_ctl`、`pg_dump`、`pg_restore`、`createdb` 是否存在；缺失仅警告并提示人工处理；报告 PG 版本与 `ledger-server` 二进制是否存在。
2. **建 `ledger` 用户**：不存在时 `useradd -r -u 999 -s /usr/sbin/nologin -d /var/lib/ledger ledger`（gid 65534）；已存在则跳过（幂等）。
3. **路径检查**：要求 `$HOME/workspace` 存在（挂载缺失即报错停住），创建运行目录、备份目录、`deploy`、`trading-loop`、`bin`。
4. **模式校验/初始化**（见上）。
5. **安装脚本与 unit**：复制 `run-postgres.sh`、`backup.sh`、`bootstrap.sh` 到运行目录 `deploy/`，将 `__HOME__` 替换为真实 `$HOME`（systemd 占位统一 `__HOME__`）；安装 4 个 unit 到 `SYSTEMD_DIR` 并替换 `__HOME__`；如源码树存在 `trading-loop/ledger_client.py` 则复制到运行目录；执行 `systemctl daemon-reload` 并 `systemctl enable ledger-postgres.service ledger-server.service ledger-outbox-worker.timer`（默认 **不 start**，仅 `--start` 才启动）。
6. **env 模板**：`$HOME/workspace/ledger-runtime/ledger.env` 不存在时生成 chmod 600 模板（占位 `LEDGER_API_TOKEN=CHANGE_ME`、无真实凭据）并提示人工填写；已存在则 chmod 600 且**不覆盖**。
7. **`--start` 保护**：若 env 仍是 `LEDGER_API_TOKEN=CHANGE_ME` 则拒绝启动并报错；随后依次启动 postgres、server、outbox timer。

## 数据

- 运行根：`$HOME/workspace/ledger-runtime/`
  - `pgdata/`（需存在且含合法 `PG_VERSION`）
  - `deploy/`（安装后的脚本）
  - `trading-loop/ledger_client.py`
  - `bin/ledger-server`（由使用者从仓库构建安装，bootstrap 仅报告）
  - `ledger.env`（chmod 600 模板/人工填写）
  - `backup/`（备份归档与 `.sha256`）
- 用户/组映射：`ledger` uid 999，gid 65534；pgdata 归属自动修正为 `999:65534`（reuse 模式发现不一致时 `chown -R`）。
- 临时恢复产物：`$RUNTIME_ROOT/.restore-socket`（结束后删除）、`$RUNTIME_ROOT/restore-pg.log`。

## 校验

- 脚本 `bash -n ledger/deploy/bootstrap.sh` 通过，`set -euo pipefail`，`--help` 输出用法。
- 模式互斥：同时给 `--restore` 与 `--init-empty` 返回非零。
- 默认/reuse：`pgdata` 缺失或存在但无 `PG_VERSION` -> 报错退出，不 initdb；`PG_VERSION` 与便携 PG 大版本不一致 -> 报错退出；`$HOME/workspace` 不存在 -> 报错退出。
- `--restore`：归档不存在/不可读、`pg_restore -l` 失败、sha256 校验失败（存在 sidecar 时）、`pgdata` 非空 -> 报错退出且不覆盖。
- `--init-empty`：`pgdata` 非空 -> 报错退出；`initdb` 后必须存在 `PG_VERSION`。
- env：不存在时创建 chmod 600 模板；已存在时不覆盖；`--start` 时检测 `CHANGE_ME` 占位。
- 验收命令：
  - `bash -n ledger/deploy/bootstrap.sh ledger/deploy/*.sh`
  - `ledger/deploy/bootstrap.sh --help`
  - 在非生产 HOME/临时目录演练三路径（reuse / restore / init-empty），确认不明状态均非零退出。

## 非目标

- 不自动下载/安装 Go、Node、Python、PostgreSQL 或系统包。
- 不在仓库写入任何真实凭据/token。
- 不自动构建 `ledger-server` 二进制，不自动执行数据库迁移。
- 不把 thin client 接入实盘脚本。
- 不覆盖已有 env 文件，不隐式初始化空数据库。
- 不修改 `ledger/docs/design/README.md`。

## 失败处理

- **情况不明即停**：目录非空但无 `PG_VERSION`、版本不匹配、挂载/路径不存在、目标非空、归档校验失败，均非零退出并保留现场，绝不 initdb 开空账。
- 工具链缺失只警告不阻断脚本安装，但在需要 PG 工具的模式中 `require_pg_tool` 会明确报错并提示不要自动下载。
- 恢复中途 `pg_restore` 或 `createdb` 失败：停止临时 postgres、清理临时 socket，保留新 pgdata 供排查，脚本非零退出。
- 用户已存在则幂等跳过；`useradd` 失败退出。
- env 模板生成后若 `--start` 且仍为 `CHANGE_ME` 则拒绝启动；已有 env 仅校正权限不重写内容。
- 所有失败信息以 `[bootstrap] ERROR/WARNING` 前缀输出，便于日志检索。

## 变更记录

- 2026-12-30（实施中）：新增 bootstrap 脚本：工具链只读检查、幂等建用户、__HOME__ 占位替换安装 units、三路径（reuse/restore/init-empty）、env 占位模板与 `--start` 保护。
