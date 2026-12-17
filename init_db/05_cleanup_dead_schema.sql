-- Audit fixes 2026-12-17, batch 3 (hm stand).
-- Drop dead columns/table left over from older schema versions.
-- Safe to run more than once.

BEGIN;

DROP TABLE IF EXISTS public.translation_stats;
ALTER TABLE public.events DROP COLUMN IF EXISTS retry_count;
ALTER TABLE public.system_stats DROP COLUMN IF EXISTS val_text;

COMMIT;
