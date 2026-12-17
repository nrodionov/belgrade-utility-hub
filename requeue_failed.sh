#!/bin/bash
# Put failed/dead active events back into the translation queue.
# Usage: requeue_failed.sh [db_container]
set -euo pipefail

CONTAINER="${1:-belgrade_db_hm}"
docker exec "$CONTAINER" psql -U "${POSTGRES_USER:-belgrade_user}" -d "${POSTGRES_DB:-belgrade_monitor}" -v ON_ERROR_STOP=1 -c "
UPDATE events
SET translation_status = 'pending',
    attempts = 0,
    next_attempt_at = now(),
    last_error = NULL
WHERE translation_status IN ('failed', 'dead')
  AND end_time >= now();
SELECT count(*) AS requeued FROM events WHERE translation_status = 'pending';
"
