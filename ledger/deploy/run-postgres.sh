#!/usr/bin/env bash
# Launch PostgreSQL from the portable PG distribution, dropping to ledger uid 999.
#
# Usage: run-postgres.sh [--help]
#   Usually ExecStart of ledger-postgres.service, but can be run manually as root.
#   Never runs initdb: pgdata/PG_VERSION must already exist (bootstrap.sh owns
#   initdb/restore decisions).
#
# Environment overrides:
#   LEDGER_PGDATA          default __HOME__/workspace/ledger-runtime/pgdata
#                          (inside systemd the unit sets /var/lib/ledger/pgdata,
#                          which is BindPaths-mounted from that location)
#   LEDGER_PG_PORT         default 55432 (listens on 127.0.0.1 only)
#   LEDGER_PG_SOCKET_DIR   default /tmp (unix socket directory)
#   LEDGER_PG_ROOT         portable PG root (bin/, lib/) default
#                          __HOME__/workspace/tools/pg/dist
#   LEDGER_PG_BIN          explicit bin directory override
#
# Path placeholders __HOME__ are replaced by bootstrap.sh on install; when run
# directly from the repo they are expanded to $HOME at runtime.
set -euo pipefail

usage() {
  sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'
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

PGDATA="${LEDGER_PGDATA:-__HOME__/workspace/ledger-runtime/pgdata}"
PGDATA="$(expand_home "$PGDATA")"
PGPORT="${LEDGER_PG_PORT:-55432}"
SOCKET_DIR="${LEDGER_PG_SOCKET_DIR:-/tmp}"
PG_ROOT="$(expand_home "${LEDGER_PG_ROOT:-__HOME__/workspace/tools/pg/dist}")"

if [[ -n "${LEDGER_PG_BIN:-}" ]]; then
  PG_BIN="$LEDGER_PG_BIN"
elif [[ -x /opt/ledger-pg/bin/postgres ]]; then
  # Preferred inside systemd (BindReadOnlyPaths -> /opt/ledger-pg).
  PG_BIN=/opt/ledger-pg/bin
elif [[ -x "$PG_ROOT/bin/postgres" ]]; then
  PG_BIN="$PG_ROOT/bin"
else
  echo "ERROR: portable postgres binary not found (checked /opt/ledger-pg/bin, $PG_ROOT/bin)." >&2
  echo "       Run bootstrap.sh toolchain check; do not download binaries automatically." >&2
  exit 1
fi

if [[ ! -x "$PG_BIN/postgres" ]]; then
  echo "ERROR: $PG_BIN/postgres is missing or not executable" >&2
  exit 1
fi

if [[ ! -f "$PGDATA/PG_VERSION" ]]; then
  echo "ERROR: $PGDATA/PG_VERSION not found; refusing to initdb from run-postgres.sh." >&2
  echo "       Use bootstrap.sh --restore <archive> or explicitly --init-empty." >&2
  exit 1
fi

# Idempotently create ledger user (uid 999) if running as root.
if ! id ledger >/dev/null 2>&1; then
  if [[ "$(id -u)" -eq 0 ]]; then
    if ! useradd -r -u 999 -s /usr/sbin/nologin -d /var/lib/ledger ledger; then
      echo "ERROR: failed to create ledger user (uid 999); if /etc is read-only under systemd, run bootstrap.sh first." >&2
      exit 1
    fi
  else
    echo "ERROR: user 'ledger' does not exist and script is not running as root" >&2
    exit 1
  fi
fi

if [[ -n "$SOCKET_DIR" && "$SOCKET_DIR" != "/tmp" ]]; then
  if [[ "$(id -u)" -eq 0 ]]; then
    mkdir -p "$SOCKET_DIR"
    chown 999:65534 "$SOCKET_DIR" || true
    chmod 700 "$SOCKET_DIR" || true
  fi
fi

# libpq / portable PG need lib dirs relative to binary distribution.
export LD_LIBRARY_PATH="$PG_BIN/../lib:${LD_LIBRARY_PATH:-}"
export PGPORT="$PGPORT"

exec setpriv --reuid=999 --regid=65534 --clear-groups \
  "$PG_BIN/postgres" \
  -D "$PGDATA" \
  -p "$PGPORT" \
  -c listen_addresses=127.0.0.1 \
  -c unix_socket_directories="$SOCKET_DIR"
