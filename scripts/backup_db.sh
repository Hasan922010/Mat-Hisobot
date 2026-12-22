#!/usr/bin/env bash
# Kunlik PostgreSQL zaxira nusxasi (VPS cron uchun: 0 3 * * * /opt/mat-hisobot/scripts/backup_db.sh)
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/opt/mat-hisobot/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
COMPOSE_DIR="${COMPOSE_DIR:-/opt/mat-hisobot}"
DB_USER="${DB_USER:-postgres}"
DB_NAME="${DB_NAME:-mat_hisobot}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_FILE="${BACKUP_DIR}/mat_hisobot_${STAMP}.sql.gz"

cd "$COMPOSE_DIR"
docker compose exec -T db pg_dump -U "$DB_USER" "$DB_NAME" | gzip -9 > "$OUT_FILE"
find "$BACKUP_DIR" -name "mat_hisobot_*.sql.gz" -type f -mtime +"$RETENTION_DAYS" -delete
echo "Backup OK: $OUT_FILE"
