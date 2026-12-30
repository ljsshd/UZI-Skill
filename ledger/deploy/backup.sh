#!/usr/bin/env bash
# Example daily logical backup for the ledger PostgreSQL database.
# Usage: DATABASE_URL=postgres://... BACKUP_DIR=/var/backups/ledger ./deploy/backup.sh
set -euo pipefail

if [[ -z "${DATABASE_URL:-}" ]]; then
  echo "ERROR: DATABASE_URL is required" >&2
  exit 1
fi
BACKUP_DIR="${BACKUP_DIR:-/var/backups/ledger}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"

OUT="$BACKUP_DIR/ledger-$STAMP.dump"
pg_dump "$DATABASE_URL" --format=custom --no-owner --no-privileges --file="$OUT"
sha256sum "$OUT" > "$OUT.sha256"

# Keep recent backups only.
find "$BACKUP_DIR" -type f -name 'ledger-*.dump*' -mtime +"$RETENTION_DAYS" -delete
echo "backup ok: $OUT"
