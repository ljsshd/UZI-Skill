#!/usr/bin/env bash
# Daily logical backup for the ledger PostgreSQL database (custom format).
#
# Usage:
#   DATABASE_URL='postgres://USER@HOST:PORT/DB?sslmode=disable' ./backup.sh
#   PGHOST=127.0.0.1 PGPORT=55432 PGUSER=ledger PGDATABASE=ledger ./backup.sh
#   ./backup.sh --help
#
# Connection (choose ONE mode; libpq env vars are honored):
#   1) DATABASE_URL set -> used as pg_dump target.
#   2) otherwise PGDATABASE is required; PGHOST/PGPORT/PGUSER/PGPASSWORD or
#      ~/.pgpass / PGPASSFILE supply the rest. No credentials are stored here.
#
# Environment:
#   DATABASE_URL       optional DSN (mode 1)
#   PGDATABASE         required in mode 2
#   PGHOST/PGPORT/PGUSER/PGPASSWORD/PGPASSFILE  optional libpq settings (mode 2)
#   BACKUP_DIR         default __HOME__/workspace/ledger-runtime/backup
#                      (__HOME__ expands to $HOME at runtime; bootstrap.sh also
#                      substitutes it when installing the script)
#   RETENTION_DAYS     default 14 (local retention; only cleaned after success)
#   PG_BIN             directory containing pg_dump/pg_restore; default
#                      auto-detected portable __HOME__/workspace/tools/pg/dist/bin
#                      or PATH
#   PG_DUMP / PG_RESTORE  explicit tool overrides (optional)
#
# Behavior:
#   - flock prevents concurrent runs.
#   - Writes to temp file, validates with `pg_restore -l`, atomically renames
#     into place, then atomically writes <dump>.sha256 manifest.
#   - Failure leaves old backups untouched (retention runs only on success).
set -euo pipefail

usage() {
  sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  usage
  exit 0
fi
if [[ $# -gt 0 ]]; then
  echo "ERROR: unknown argument: $1 (try --help)" >&2
  exit 2
fi

expand_home() {
  local value="$1"
  printf '%s' "${value//__HOME__/${HOME:-/root}}"
}

BACKUP_DIR_INPUT="${BACKUP_DIR:-__HOME__/workspace/ledger-runtime/backup}"
BACKUP_DIR="$(expand_home "$BACKUP_DIR_INPUT")"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
PG_ROOT="$(expand_home "${LEDGER_PG_ROOT:-__HOME__/workspace/tools/pg/dist}")"

if [[ -n "${PG_BIN:-}" ]]; then
  PG_BIN_DIR="$PG_BIN"
elif [[ -x "$PG_ROOT/bin/pg_dump" ]]; then
  PG_BIN_DIR="$PG_ROOT/bin"
else
  PG_BIN_DIR=""
fi

resolve_tool() {
  local override_var="$1" tool="$2"
  local override="${!override_var:-}"
  if [[ -n "$override" ]]; then
    printf '%s' "$override"
    return 0
  fi
  if [[ -n "$PG_BIN_DIR" && -x "$PG_BIN_DIR/$tool" ]]; then
    printf '%s' "$PG_BIN_DIR/$tool"
    return 0
  fi
  if command -v "$tool" >/dev/null 2>&1; then
    command -v "$tool"
    return 0
  fi
  echo "ERROR: $tool not found (set PG_BIN or $override_var)" >&2
  return 1
}

PG_DUMP_BIN="$(resolve_tool PG_DUMP pg_dump)"
PG_RESTORE_BIN="$(resolve_tool PG_RESTORE pg_restore)"

if [[ -n "${DATABASE_URL:-}" ]]; then
  CONN_TARGET="$DATABASE_URL"
  CONN_MODE="DATABASE_URL"
elif [[ -n "${PGDATABASE:-}" ]]; then
  CONN_TARGET="$PGDATABASE"
  CONN_MODE="PG* env"
else
  echo "ERROR: database connection not configured." >&2
  echo "       Set DATABASE_URL, or PGDATABASE plus PGHOST/PGPORT/PGUSER (and password via env/.pgpass)." >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
LOCK_FILE="$BACKUP_DIR/.backup.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "ERROR: another backup is already running (lock: $LOCK_FILE)" >&2
  exit 1
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$BACKUP_DIR/ledger-$STAMP.dump"
OUT_SHA="$OUT.sha256"
TMP="$BACKUP_DIR/.ledger-$STAMP.dump.tmp.$$"
TMP_SHA="$BACKUP_DIR/.ledger-$STAMP.sha256.tmp.$$"

cleanup_tmp() {
  rm -f -- "$TMP" "$TMP_SHA"
}
trap cleanup_tmp EXIT

if [[ -e "$OUT" ]]; then
  echo "ERROR: backup target already exists: $OUT" >&2
  exit 1
fi

export LD_LIBRARY_PATH="${PG_BIN_DIR:+$PG_BIN_DIR/../lib:}${LD_LIBRARY_PATH:-}"

# 1) Dump to temp file (custom format).
"$PG_DUMP_BIN" --format=custom --no-owner --no-privileges --file="$TMP" "$CONN_TARGET"
if [[ ! -s "$TMP" ]]; then
  echo "ERROR: pg_dump produced an empty file" >&2
  exit 1
fi

# 2) Validate archive before publishing.
"$PG_RESTORE_BIN" -l "$TMP" >/dev/null

# 3) Atomic rename into final location.
mv -f -- "$TMP" "$OUT"

# 4) Atomic sha256 manifest (filename relative to backup dir).
(
  cd "$BACKUP_DIR"
  sha256sum "$(basename "$OUT")" > "$TMP_SHA"
)
mv -f -- "$TMP_SHA" "$OUT_SHA"

# 5) Retention only after a fully successful backup.
find "$BACKUP_DIR" -maxdepth 1 -type f \
  \( -name 'ledger-*.dump' -o -name 'ledger-*.dump.sha256' \) \
  -mtime +"$RETENTION_DAYS" -delete

echo "backup ok: $OUT (mode=$CONN_MODE, retention=${RETENTION_DAYS}d)"
