-- Audit fixes 2026-12-17, batch 2 follow-up (hm stand).
-- 1) Collapse the remaining historical water duplicates (old plan/vesti rows)
--    by (title_sr, day in Belgrade time).
-- 2) Mark previously faked "success" translations for >10000-char descriptions
--    as skipped, matching the updated translator policy.
--
-- Safe to run more than once.

BEGIN;

DELETE FROM public.events e
USING (
    SELECT id,
           row_number() OVER (
               PARTITION BY title_sr, (start_time AT TIME ZONE 'Europe/Belgrade')::date
               ORDER BY id DESC
           ) AS rn
    FROM public.events
    WHERE category = 'water'
) d
WHERE e.id = d.id AND d.rn > 1;

UPDATE public.events
SET translation_status = 'skipped',
    attempts = GREATEST(attempts, 5),
    next_attempt_at = NULL,
    last_error = 'description too long (>10000 chars)'
WHERE length(description_sr) > 10000
  AND translation_status = 'success'
  AND title_ru = title_sr;

COMMIT;
