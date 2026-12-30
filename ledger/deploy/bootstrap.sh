#!/usr/bin/env bash
# Ledger host bootstrap / VM-recovery helper.
#
# Usage:
#   sudo ./bootstrap.sh [--start] [--restore <archive>] [--init-empty]
#   ./bootstrap.sh --help
#
# Modes (mutually exclusive; default = reuse existing pgdata):
#   (default)            Reuse __HOME__/workspace/ledger-runtime/pgdata only if
#                        PG_VERSION exists and matches the portable PG major
#                        version. Missing/ambiguous dirs stop with an error.
#   --restore <archive>  Validate the custom-format archive (pg_restore -l and,
#                        if present, <archive>.sha256), initialize a fresh
#                        cluster into an EMPTY pgdata dir and restore into an
#                        empty "ledger" database. Non-empty pgdata stops.
#   --init-empty         Explicitly initialize an empty cluster with initdb.
#                        Refuses non-empty pgdata. Never implicit.
#
# Units / start behavior:
#   - Copies deploy scripts and unit files to the runtime tree / systemd,
#     replacing __HOME__ with $HOME, then runs systemctl daemon-reload and
#     ENABLEs ledger-postgres.service, ledger-server.service and
#     ledger-outbox-worker.timer. Units are NOT started by default; pass
#     --start to start them after verification (refuses if env token is still
#     the CHANGE_ME placeholder).
#
# Toolchain:
#   Reports go / node / python3 / setpriv / flock and portable PG binaries
#   (__HOME__/workspace/tools/pg/dist/bin/*). Never downloads anything.
#
# Env file:
#   If __HOME__/workspace/ledger-runtime/ledger.env is missing, writes a
#   chmod 600 template with placeholder token CHANGE_ME and instructions. Never
#   writes real credentials and never overwrites an existing env file.
set -euo pipefail

usage() {
  sed -n '2,39p' "$0" | sed 's/^# \{0,1\}//'
}

START=0
MODE="reuse"
ARCHIVE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h)
      usage
      exit 0
      ;;
    --start)
      START=1
      shift
      ;;
    --restore)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --restore requires an archive path" >&2
        exit 2
      fi
      if [[ "$MODE" != "reuse" ]]; then
        echo "ERROR: --restore and --init-empty are mutually exclusive" >&2
        exit 2
      fi
      MODE="restore"
      ARCHIVE="$2"
      shift 2
      ;;
    --init-empty)
      if [[ "$MODE" != "reuse" ]]; then
        echo "ERROR: --restore and --init-empty are mutually exclusive" >&2
        exit 2
      fi
      MODE="init-empty"
      shift
      ;;
    *)
      echo "ERROR: unknown argument: $1 (try --help)" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${HOME:?HOME must be set}"
WORK_ROOT="$HOME_DIR/workspace"
PG_ROOT="${LEDGER_PG_ROOT:-$WORK_ROOT/tools/pg/dist}"
PG_BIN="$PG_ROOT/bin"
RUNTIME_ROOT="${LEDGER_RUNTIME_ROOT:-$WORK_ROOT/ledger-runtime}"
PGDATA_DIR="${LEDGER_PGDATA:-$RUNTIME_ROOT/pgdata}"
BACKUP_DIR="${BACKUP_DIR:-$RUNTIME_ROOT/backup}"
DEPLOY_DEST="$RUNTIME_ROOT/deploy"
ENV_FILE="$RUNTIME_ROOT/ledger.env"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
UNITS=(ledger-postgres.service ledger-server.service ledger-outbox-worker.service ledger-outbox-worker.timer)
DEPLOY_FILES=(run-postgres.sh backup.sh bootstrap.sh "$UNITS")
LEDGER_UID=999
LEDGER_GID=65534

log() { printf '[bootstrap] %s\n' "$*"; }
warn() { printf '[bootstrap] WARNING: %s\n' "$*" >&2; }
die() { printf '[bootstrap] ERROR: %s\n' "$*" >&2; exit 1; }

report_tool() {
  local label="$1" path="$2"
  if [[ -x "$path" ]]; then
    log "toolchain OK: $label -> $path"
  else
    warn "toolchain MISSING: $label -> $path (not downloaded automatically)"
  fi
}

check_toolchain() {
  log "=== toolchain check (report only, no auto-download) ==="
  if command -v go >/dev/null 2>&1; then
    log "toolchain OK: go -> $(command -v go) ($(go version 2>/dev/null || echo version unavailable))"
  else
    warn "toolchain MISSING: go (needed to build ledger-server separately)"
  fi
  if command -v node >/dev/null 2>&1; then
    log "toolchain OK: node -> $(command -v node) ($(node --version 2>/dev/null || echo version unavailable))"
  else
    warn "toolchain MISSING: node (needed to build web frontend separately)"
  fi
  if command -v npm >/dev/null 2>&1; then
    log "toolchain OK: npm -> $(command -v npm)"
  else
    warn "toolchain MISSING: npm"
  fi
  if command -v python3 >/dev/null 2>&1; then
    log "toolchain OK: python3 -> $(command -v python3) ($(python3 --version 2>/dev/null || echo version unavailable))"
  else
    warn "toolchain MISSING: python3 (needed by outbox worker)"
  fi
  for tool in setpriv flock sha256sum; do
    if command -v "$tool" >/dev/null 2>&1; then
      log "toolchain OK: $tool -> $(command -v "$tool")"
    else
      warn "toolchain MISSING: $tool"
    fi
  done
  for tool in postgres initdb pg_ctl pg_dump pg_restore createdb; do
    report_tool "pg/$tool" "$PG_BIN/$tool"
  done
  if [[ -x "$PG_BIN/postgres" ]]; then
    log "portable PG version: $("$PG_BIN/postgres" --version 2>/dev/null || echo unknown)"
  fi
  if [[ -x "$RUNTIME_ROOT/bin/ledger-server" ]]; then
    log "ledger-server binary present: $RUNTIME_ROOT/bin/ledger-server"
  else
    warn "ledger-server binary missing: $RUNTIME_ROOT/bin/ledger-server (build from repo and install before starting)"
  fi
}

require_root() {
  if [[ "$(id -u)" -ne 0 && "$SYSTEMD_DIR" == "/etc/systemd/system" ]]; then
    die "bootstrap.sh must run as root (needs useradd, systemd units, pgdata ownership)"
  fi
}

require_pg_tool() {
  local tool="$1"
  [[ -x "$PG_BIN/$tool" ]] || die "portable PG tool missing: $PG_BIN/$tool (run toolchain check; do not auto-download)"
}

ensure_paths() {
  [[ -d "$WORK_ROOT" ]] || die "workspace path missing: $WORK_ROOT (mount missing? refusing to continue)"
  mkdir -p "$RUNTIME_ROOT" "$BACKUP_DIR" "$DEPLOY_DEST" "$RUNTIME_ROOT/trading-loop" "$RUNTIME_ROOT/bin"
}

ensure_user() {
  if id ledger >/dev/null 2>&1; then
    log "user ledger already exists ($(id ledger))"
  else
    useradd -r -u "$LEDGER_UID" -s /usr/sbin/nologin -d /var/lib/ledger ledger \
      || die "failed to create ledger user uid $LEDGER_UID"
    log "created ledger user uid $LEDGER_UID"
  fi
}

expand_home_value() {
  local value="$1"
  printf '%s' "${value//__HOME__/$HOME_DIR}"
}

pg_major_version() {
  require_pg_tool postgres
  local ver
  ver="$("$PG_BIN/postgres" --version 2>/dev/null | sed -n 's/.* \([0-9][0-9]*\)\..*/\1/p' | head -n 1)"
  [[ -n "$ver" ]] || die "cannot determine portable PostgreSQL major version from $PG_BIN/postgres --version"
  printf '%s' "$ver"
}

data_dir_version() {
  local file="$1/PG_VERSION"
  [[ -f "$file" ]] || return 1
  tr -d '[:space:]' < "$file"
}

data_dir_is_empty() {
  local dir="$1"
  [[ ! -e "$dir" ]] && return 0
  [[ -d "$dir" ]] || return 1
  [[ -z "$(ls -A "$dir" 2>/dev/null)" ]]
}

validate_pgdata_reuse() {
  local dir="$1"
  if [[ ! -d "$dir" ]]; then
    die "pgdata directory missing: $dir; refusing to initdb implicitly (use --restore <archive> or explicit --init-empty)"
  fi
  if [[ ! -f "$dir/PG_VERSION" ]]; then
    die "pgdata is non-empty or has no PG_VERSION: $dir; ambiguous state, refusing to init empty ledger"
  fi
  local data_ver pg_ver
  data_ver="$(data_dir_version "$dir")" || die "cannot read $dir/PG_VERSION"
  pg_ver="$(pg_major_version)"
  if [[ "$data_ver" != "$pg_ver" ]]; then
    die "PostgreSQL version mismatch: pgdata PG_VERSION=$data_ver, portable binaries major=$pg_ver; refusing to start"
  fi
  if [[ ! -r "$dir/PG_VERSION" ]]; then
    die "pgdata is not readable: $dir"
  fi
  # Fix ownership if needed so uid 999 can write; stop on error.
  local owner
  owner="$(stat -c '%u:%g' "$dir/PG_VERSION")"
  if [[ "$owner" != "$LEDGER_UID:$LEDGER_GID" ]]; then
    log "fixing pgdata ownership (was $owner -> $LEDGER_UID:$LEDGER_GID): $dir"
    chown -R "$LEDGER_UID:$LEDGER_GID" "$dir" || die "failed to chown $dir to $LEDGER_UID:$LEDGER_GID"
  fi
  log "pgdata validated (reuse): $dir (PG_VERSION=$data_ver)"
}

run_as_ledger() {
  command -v setpriv >/dev/null 2>&1 || die "setpriv not found; cannot drop privileges to uid $LEDGER_UID"
  setpriv --reuid="$LEDGER_UID" --regid="$LEDGER_GID" --clear-groups "$@"
}

init_new_cluster() {
  local dir="$1"
  require_pg_tool initdb
  mkdir -p "$dir"
  chown "$LEDGER_UID:$LEDGER_GID" "$dir" || die "failed to chown $dir"
  chmod 700 "$dir" || die "failed to chmod $dir"
  export LD_LIBRARY_PATH="$PG_BIN/../lib:${LD_LIBRARY_PATH:-}"
  run_as_ledger "$PG_BIN/initdb" -D "$dir" -U ledger --encoding=UTF8 --locale=C \
    || die "initdb failed for $dir"
  [[ -f "$dir/PG_VERSION" ]] || die "initdb completed but $dir/PG_VERSION missing"
  log "initialized new empty PostgreSQL cluster: $dir (PG_VERSION=$(data_dir_version "$dir"))"
}

mode_init_empty() {
  log "=== mode: --init-empty (explicit) ==="
  if ! data_dir_is_empty "$PGDATA_DIR"; then
    die "pgdata directory is not empty: $PGDATA_DIR; refusing to overwrite (use --restore or remove manually)"
  fi
  if [[ -e "$PGDATA_DIR" && -f "$PGDATA_DIR/PG_VERSION" ]]; then
    die "pgdata already contains a cluster: $PGDATA_DIR"
  fi
  require_pg_tool initdb
  init_new_cluster "$PGDATA_DIR"
  log "empty cluster created; database 'ledger' and migrations still need to be initialized after services start"
}

stop_temp_pg() {
  local socket_dir="$1"
  if [[ -f "$PGDATA_DIR/postmaster.pid" ]]; then
    PGHOST="$socket_dir" PGPORT=55432 PGUSER=ledger \
      "$PG_BIN/pg_ctl" -D "$PGDATA_DIR" -m fast -w stop >/dev/null 2>&1 || true
  fi
}

mode_restore() {
  local archive="$1"
  log "=== mode: --restore $archive ==="
  [[ -f "$archive" ]] || die "restore archive not found: $archive"
  [[ -r "$archive" ]] || die "restore archive not readable: $archive"
  require_pg_tool pg_restore
  require_pg_tool initdb
  require_pg_tool pg_ctl
  require_pg_tool createdb

  # Validate archive integrity before touching pgdata.
  local sidecar="${archive}.sha256"
  if [[ -f "$sidecar" ]]; then
    local archive_dir archive_base
    archive_dir="$(cd -- "$(dirname -- "$archive")" && pwd)"
    archive_base="$(basename -- "$archive")"
    (cd "$archive_dir" && sha256sum -c "$(basename -- "$sidecar")") \
      || die "archive sha256 verification failed: $archive"
    log "archive sha256 verified via $sidecar"
  else
    warn "no .sha256 sidecar next to archive; skipping checksum verification"
  fi
  "$PG_BIN/pg_restore" -l "$archive" >/dev/null || die "archive validation failed (pg_restore -l): $archive"
  log "archive validated with pg_restore -l"

  if ! data_dir_is_empty "$PGDATA_DIR"; then
    die "restore target pgdata is not empty: $PGDATA_DIR; refusing to restore over existing data"
  fi
  init_new_cluster "$PGDATA_DIR"

  # Start a temporary socket-only server to restore the dump into a fresh DB.
  local socket_dir="$RUNTIME_ROOT/.restore-socket"
  local log_file="$RUNTIME_ROOT/restore-pg.log"
  rm -rf -- "$socket_dir"
  mkdir -p "$socket_dir"
  touch "$log_file"
  chown "$LEDGER_UID:$LEDGER_GID" "$socket_dir" "$log_file"
  chmod 700 "$socket_dir"

  export LD_LIBRARY_PATH="$PG_BIN/../lib:${LD_LIBRARY_PATH:-}"
  run_as_ledger "$PG_BIN/pg_ctl" -D "$PGDATA_DIR" -l "$log_file" \
    -o "-c listen_addresses='' -c unix_socket_directories=$socket_dir -p 55432" \
    -w start || die "temporary postgres failed to start (see $log_file)"

  if ! "$PG_BIN/createdb" -h "$socket_dir" -p 55432 -U ledger ledger; then
    stop_temp_pg "$socket_dir"
    die "failed to create empty database ledger"
  fi
  if ! "$PG_BIN/pg_restore" --no-owner --no-privileges \
      -h "$socket_dir" -p 55432 -U ledger -d ledger "$archive"; then
    stop_temp_pg "$socket_dir"
    die "pg_restore failed for $archive; pgdata left in $PGDATA_DIR for inspection"
  fi
  stop_temp_pg "$socket_dir"
  rm -rf -- "$socket_dir"
  log "restore complete into database ledger at $PGDATA_DIR"
}

install_runtime_and_units() {
  log "=== installing deploy scripts and systemd units ==="
  local home_escaped="${HOME_DIR//&/\\&}"
  local file
  for file in "${DEPLOY_FILES[@]}"; do
    local src="$SCRIPT_DIR/$file"
    if [[ ! -f "$src" ]]; then
      warn "deploy source missing, skipped: $src"
      continue
    fi
    local dst="$DEPLOY_DEST/$file"
    sed "s|__HOME__|$home_escaped|g" "$src" > "$dst"
    if [[ "$file" == *.sh ]]; then
      chmod 755 "$dst"
    else
      chmod 644 "$dst"
    fi
    log "installed $dst"
  done

  # Optional thin client copy (source repo layout: ../trading-loop/ledger_client.py).
  local client_src=""
  if [[ -f "$SCRIPT_DIR/../../trading-loop/ledger_client.py" ]]; then
    client_src="$SCRIPT_DIR/../../trading-loop/ledger_client.py"
  elif [[ -f "$SCRIPT_DIR/../trading-loop/ledger_client.py" ]]; then
    client_src="$SCRIPT_DIR/../trading-loop/ledger_client.py"
  fi
  if [[ -n "$client_src" ]]; then
    cp -- "$client_src" "$RUNTIME_ROOT/trading-loop/ledger_client.py"
    chmod 644 "$RUNTIME_ROOT/trading-loop/ledger_client.py"
    log "installed thin client: $RUNTIME_ROOT/trading-loop/ledger_client.py"
  else
    warn "ledger_client.py not found next to repo; outbox worker will fail until installed at $RUNTIME_ROOT/trading-loop/ledger_client.py"
  fi

  mkdir -p "$SYSTEMD_DIR" /var/lib/ledger/pgdata /opt/ledger /opt/ledger-pg
  for file in "${UNITS[@]}"; do
    local src="$SCRIPT_DIR/$file"
    if [[ ! -f "$src" ]]; then
      warn "unit source missing, skipped: $src"
      continue
    fi
    sed "s|__HOME__|$home_escaped|g" "$src" > "$SYSTEMD_DIR/$file"
    chmod 644 "$SYSTEMD_DIR/$file"
    log "installed $SYSTEMD_DIR/$file"
  done

  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload
    systemctl enable ledger-postgres.service ledger-server.service ledger-outbox-worker.timer
    log "enabled ledger-postgres.service ledger-server.service ledger-outbox-worker.timer (not started unless --start)"
  else
    warn "systemctl not available; units installed but not enabled"
  fi
}

ensure_env_file() {
  if [[ -f "$ENV_FILE" ]]; then
    log "env file exists, left untouched: $ENV_FILE"
    chmod 600 "$ENV_FILE" 2>/dev/null || warn "could not chmod 600 $ENV_FILE"
    return 0
  fi
  umask 077
  cat > "$ENV_FILE" <<'EOF'
# Ledger runtime environment template (chmod 600).
# Fill in real values manually on this host; never commit credentials/tokens.
PORT=18080
LEDGER_VERSION=0.2.0
# PostgreSQL DSN. No password is included here; use host pg_hba/pgpass or
# extend the DSN with a host-managed password. DB must exist (default ledger).
DATABASE_URL=postgres://ledger@127.0.0.1:55432/ledger?sslmode=disable
# REQUIRED: replace CHANGE_ME with a strong Bearer token before starting.
LEDGER_API_TOKEN=CHANGE_ME
# Thin client settings (outbox worker):
LEDGER_API_URL=http://127.0.0.1:18080
LEDGER_SOURCE=uzi
EOF
  chmod 600 "$ENV_FILE"
  umask 022
  log "created env template (chmod 600): $ENV_FILE"
  warn "edit $ENV_FILE and replace LEDGER_API_TOKEN=CHANGE_ME before starting services"
}

maybe_start_services() {
  if [[ "$START" -ne 1 ]]; then
    log "units enabled but not started (pass --start to start)"
    return 0
  fi
  if grep -q '^LEDGER_API_TOKEN=CHANGE_ME$' "$ENV_FILE" 2>/dev/null; then
    die "refusing --start: $ENV_FILE still has placeholder LEDGER_API_TOKEN=CHANGE_ME; fill it manually first"
  fi
  if ! command -v systemctl >/dev/null 2>&1; then
    warn "systemctl not available; cannot --start"
    return 0
  fi
  systemctl start ledger-postgres.service
  systemctl start ledger-server.service
  systemctl start ledger-outbox-worker.timer
  log "started ledger-postgres.service ledger-server.service ledger-outbox-worker.timer"
}

main() {
  check_toolchain
  require_root
  ensure_paths
  ensure_user
  case "$MODE" in
    reuse) validate_pgdata_reuse "$PGDATA_DIR" ;;
    restore) mode_restore "$ARCHIVE" ;;
    init-empty) mode_init_empty ;;
    *) die "internal error: unknown mode $MODE" ;;
  esac
  install_runtime_and_units
  ensure_env_file
  maybe_start_services
  log "bootstrap finished (mode=$MODE)"
}

main
