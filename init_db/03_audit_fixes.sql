-- Audit fixes 2026-12-17 (applied on the hm stand first).
-- 1) Deduplicate historical water-fault events: one row per municipality per day.
--    Today's rows are removed so the updated scraper (hash water_fault:<municipality>:<date>)
--    recreates them aggregated from the current bvk.rs list.
-- 2) Indexes for the main page query and filters.
--
-- Safe to run more than once.

BEGIN;

DELETE FROM public.events
WHERE category = 'water'
  AND title_sr LIKE 'Kvar na vodovodu:%'
  AND (start_time AT TIME ZONE 'Europe/Belgrade')::date = (now() AT TIME ZONE 'Europe/Belgrade')::date;

DELETE FROM public.events e
USING (
    SELECT id,
           row_number() OVER (
               PARTITION BY title_sr, (start_time AT TIME ZONE 'Europe/Belgrade')::date
               ORDER BY id DESC
           ) AS rn
    FROM public.events
    WHERE category = 'water' AND title_sr LIKE 'Kvar na vodovodu:%'
) d
WHERE e.id = d.id AND d.rn > 1;

CREATE INDEX IF NOT EXISTS idx_events_end_time ON public.events (end_time);
CREATE INDEX IF NOT EXISTS idx_events_municipality ON public.events USING gin (municipality);
CREATE INDEX IF NOT EXISTS idx_events_category_start ON public.events (category, start_time);

COMMIT;
