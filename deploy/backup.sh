#!/bin/sh
# Back up the application database (users, conversations, feedback) to a
# dated file, and delete backups older than KEEP_DAYS.
#
#     sh deploy/backup.sh                # from the repository root
#     KEEP_DAYS=30 BACKUP_DIR=/mnt/backups sh deploy/backup.sh
#
# The knowledge database changes only when documents are ingested: back it up
# after each ingestion with:  sh deploy/backup.sh aipm_rag_knowledge
#
# A backup holds students' questions. Keep it where only administrators can
# read it, and copy it off this server: a backup on the same disk does not
# survive the disk.
set -eu

DATABASE="${1:-aipm_rag_app}"
BACKUP_DIR="${BACKUP_DIR:-backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
HERE="$(cd "$(dirname "$0")" && pwd)"

case "$DATABASE" in
    aipm_rag_app | aipm_rag_knowledge) ;;
    *) echo "Unknown database: $DATABASE" >&2; exit 2 ;;
esac

umask 077
mkdir -p "$BACKUP_DIR"
target="$BACKUP_DIR/$DATABASE-$(date -u +%Y%m%dT%H%M%SZ).dump"

# Written under another name first, so that a failed dump is never mistaken
# for a backup.
docker compose -f "$HERE/compose.yaml" --env-file "$HERE/.env" exec -T db \
    sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$1"' sh "$DATABASE" > "$target.partial"
mv "$target.partial" "$target"

find "$BACKUP_DIR" -name "$DATABASE-*.dump" -mtime "+$KEEP_DAYS" -delete
find "$BACKUP_DIR" -name "*.partial" -mtime +1 -delete

echo "Wrote $target"
