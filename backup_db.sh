#!/bin/bash
# Daily PostgreSQL backup for the Belgrade Utility Hub stack.
# Usage: backup_db.sh [container] [db] [user] [backup_dir]
set -euo pipefail

CONTAINER="${1:-belgrade_db_hm}"
DB="${2:-belgrade_monitor}"
USER="${3:-belgrade_user}"
BACKUP_DIR="${4:-/root/backups/belgrade_hm}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
FILE="$BACKUP_DIR/${DB}_$(date +%Y%m%d-%H%M%S).sql.gz"

docker exec "$CONTAINER" pg_dump -U "$USER" -d "$DB" --clean --if-exists | gzip -9 > "$FILE.tmp"
mv "$FILE.tmp" "$FILE"
chmod 600 "$FILE"

# Keep the newest 14 days, drop older compressed dumps.
find "$BACKUP_DIR" -maxdepth 1 -type f -name "${DB}_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
echo "backup: $FILE ($(du -h "$FILE" | cut -f1))"
