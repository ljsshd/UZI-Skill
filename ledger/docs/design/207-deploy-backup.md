# 部署单元与备份脚本设计

- 状态：实施中
- 日期：2026-12-30
- 文件：`ledger/deploy/ledger-postgres.service`、`run-postgres.sh`、`ledger-server.service`、`ledger-outbox-worker.service`、`ledger-outbox-worker.timer`、`backup.sh`

## 目的

在单机（含 VM 迁移场景）上以 systemd 托管便携 PostgreSQL、ledger-server 与 UZI outbox worker；提供可配置、原子、可校验的 `pg_dump -Fc` 逻辑备份，不存放真实凭据。

## 接口

### 路径约定

- 便携 PG：`__HOME__/workspace/tools/pg/dist`（`bin/postgres` 等），systemd 内只读绑定到 `/opt/ledger-pg`。
- 运行数据：`__HOME__/workspace/ledger-runtime/`，systemd 内绑定到 `/opt/ledger`。
  - `pgdata/` 绑定到 `/var/lib/ledger/pgdata`
  - `deploy/` 绑定到 `/opt/ledger/deploy`
  - `ledger.env`、`bin/ledger-server`、`trading-loop/ledger_client.py`、`ledger_outbox.sqlite3`
- 占位符 `__HOME__`：unit 与 deploy 脚本安装时由 `bootstrap.sh` 替换为真实 `$HOME`；直接在仓库手动运行脚本时脚本内 `expand_home()` 也会展开为 `$HOME`。
- PostgreSQL：仅监听 `127.0.0.1:55432`；socket 目录可配（unit 设 `/tmp`，可覆盖 `LEDGER_PG_SOCKET_DIR`）；宿主用户 `ledger` uid 999 / gid 65534，`setpriv --reuid=999 --regid=65534 --clear-groups` 降权。

### 服务单元

- `ledger-postgres.service`：
  - `Type=simple`；`ExecStart=/opt/ledger/deploy/run-postgres.sh`（脚本安装位置约定为运行目录 `deploy/run-postgres.sh`，经 BindPaths 暴露在 `/opt/ledger/deploy`）。
  - 因需先幂等建用户再 `setpriv` 降权，服务以 root 启动脚本；`bootstrap.sh` 预建用户。
  - `BindReadOnlyPaths=__HOME__/workspace/tools/pg/dist:/opt/ledger-pg`、`BindPaths=.../pgdata:/var/lib/ledger/pgdata`、`BindPaths=.../deploy:/opt/ledger/deploy`。
  - `ProtectHome=true` + `PrivateTmp=true` + `ProtectSystem=strict`：systemd 先挂 `ProtectHome` 再应用 `BindPaths`，仅显式列出的路径被重新暴露，组合自洽；`ReadWritePaths=/var/lib/ledger/pgdata`。
  - `Restart=on-failure`、`RestartSec=3`、`KillSignal=SIGINT`、`TimeoutStopSec=120`，日志到 journald（`SyslogIdentifier=ledger-postgres`）。
- `run-postgres.sh`：
  - 幂等创建 `ledger` 用户（uid 999，gid 65534）；校验 `pgdata/PG_VERSION` 存在（**从不 initdb**，否则报错退出）；`setpriv` 降权 `exec postgres -D <pgdata> -p 55432 -c listen_addresses=127.0.0.1`。
  - 环境覆盖：`LEDGER_PGDATA`、`LEDGER_PG_PORT`、`LEDGER_PG_SOCKET_DIR`、`LEDGER_PG_ROOT`、`LEDGER_PG_BIN`。
- `ledger-server.service`：
  - `After/Wants=ledger-postgres.service`（另有 `network-online.target`），`User=ledger`、`Group=ledger`，`WorkingDirectory=/opt/ledger`。
  - `EnvironmentFile=/opt/ledger/ledger.env`（占位模板由 bootstrap 生成，chmod 600，不含真实凭据），`ExecStart=/opt/ledger/bin/ledger-server`，`Restart=on-failure`。
  - `BindPaths=__HOME__/workspace/ledger-runtime:/opt/ledger` 与 `ProtectHome=true` 组合自洽；`ReadWritePaths=-/var/log/ledger /opt/ledger`；其余加固（`NoNewPrivileges`、`PrivateTmp`、`ProtectSystem=strict` 等）不与 BindPaths 冲突。
- `ledger-outbox-worker.service`（`Type=oneshot`）：
  - 执行 `/usr/bin/python3 /opt/ledger/trading-loop/ledger_client.py worker --once --timeout 5`，`EnvironmentFile` 同上并设 `LEDGER_OUTBOX_PATH=/opt/ledger/ledger_outbox.sqlite3`。
  - 薄客户端不接入实盘脚本，接入待双跑批准。
- `ledger-outbox-worker.timer`：`OnCalendar=*:0/1`、`Persistent=true`、`AccuracySec=5s`。

### 备份脚本 `backup.sh`

- 用法：`./backup.sh` 或 `./backup.sh --help`；`set -euo pipefail`。
- 连接参数二选一（不存真实凭据）：
  1. `DATABASE_URL` 已设 -> 作为 `pg_dump` 目标；
  2. 否则必须设 `PGDATABASE`，配合 `PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` / `PGPASSFILE`（libpq 环境或 `~/.pgpass`）。
- 工具路径：`PG_DUMP` / `PG_RESTORE` 显式覆盖；或 `PG_BIN` 目录；或自动探测便携目录 `__HOME__/workspace/tools/pg/dist/bin`，最后回退 `PATH`。
- 备份目录：`BACKUP_DIR`，默认 `__HOME__/workspace/ledger-runtime/backup`，运行时将 `__HOME__` 展开为 `$HOME`。
- 保留：`RETENTION_DAYS` 默认 14，仅在本机且仅在本次备份完全成功后清理旧备份。
- 输出：`ledger-<UTC时间戳>.dump`（`pg_dump -Fc --no-owner --no-privileges`）与同名 `.sha256` 清单（清单记录相对备份目录的文件名）。
- 并发：`flock -n` 锁 `<BACKUP_DIR>/.backup.lock`。
- 流程：写临时文件 -> `pg_restore -l` 校验 -> 原子 `mv` 发布 dump -> 原子写 `.sha256` -> 成功后才按保留期 `find -mtime +N -delete`。失败时清理临时文件且不删旧备份。

## 数据

- 运行配置 `ledger.env`（模板由 `bootstrap.sh` 生成，chmod 600）：
  `PORT=18080`、`LEDGER_VERSION=0.2.0`、`DATABASE_URL=postgres://ledger@127.0.0.1:55432/ledger?sslmode=disable`、`LEDGER_API_TOKEN=CHANGE_ME`、`LEDGER_API_URL=http://127.0.0.1:18080`、`LEDGER_SOURCE=uzi`。README/模板中明确 `CHANGE_ME` 必须人工替换，仓库不写真实凭据。
- pgdata 归属 `ledger`（999:65534），权限 700；`PG_VERSION` 必须与便携 PG 大版本一致（由 `bootstrap.sh` 校验）。

## 校验

- 所有脚本 `bash -n ledger/deploy/*.sh` 通过，且 `set -euo pipefail`。
- 每个脚本支持 `--help` 或在头部注释完整用法。
- `run-postgres.sh`：`--help` 可用；缺失 pgdata / `PG_VERSION` 时非零退出且不 initdb；缺失 PG 二进制时报错提示，不自动下载。
- `backup.sh --help` 可用；未配置连接参数时明确报错退出；`pg_restore -l` 校验通过后才发布；sha256 清单可 `sha256sum -c` 校验。
- systemd 单元可用 `systemd-analyze verify`（在目标主机上）检查；`bootstrap.sh` 安装时校验 `__HOME__` 已替换。
- 验收命令：
  - `bash -n ledger/deploy/*.sh`
  - `ledger/deploy/backup.sh --help`
  - `ledger/deploy/run-postgres.sh --help`
  - `cd ledger && go build ./...`（确认托管挂载未破坏构建）

## 非目标

- 不自动下载或安装任何系统包 / PG 二进制。
- 不在 unit 或脚本中存放真实 token、密码或私钥。
- 不负责首次 initdb 或恢复（由 `bootstrap.sh` 显式模式负责）。
- 不做异地备份 / 对象存储上传 / 定时任务安装（备份可由宿主 cron 或系统 timer 调用，本设计不新增备份 timer）。
- 不把薄客户端接入实盘脚本。

## 失败处理

- postgres 进程崩溃：systemd `Restart=on-failure`，停止发 `SIGINT` 并留 120s 完成检查点；启动前校验失败（无 PG_VERSION / 用户缺失等）直接失败到 journald，不静默初始化。
- 备份失败：`trap` 清理临时文件，旧备份与旧清单保留，退出非零；锁冲突直接退出避免并发覆盖；`pg_dump` 产物为空或 `pg_restore -l` 校验失败不发布。
- `DATABASE_URL` 与 `PG*` 均未配置时报错并说明两种模式。
- 连接失败时 `set -e` 中止，不删旧备份。
- 服务配置冲突防护：`ProtectHome=true` 与 `BindPaths` 显式配对并在 unit 注释说明，仅暴露所需路径；`ReadWritePaths` 只放开必要写路径。

## 变更记录

- 2026-12-30（实施中）：新增/更新 `ledger-postgres.service`、`run-postgres.sh`、`ledger-server.service`、`ledger-outbox-worker.service`、`ledger-outbox-worker.timer`、`backup.sh`；统一 `__HOME__` 占位与 BindPaths 路径约定。
