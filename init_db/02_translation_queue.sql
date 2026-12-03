-- Translation retry queue (matches scraper/main.py since fff9e98).
-- Idempotent: safe to run on an existing database more than once.

ALTER TABLE public.events ADD COLUMN IF NOT EXISTS attempts integer DEFAULT 0;
ALTER TABLE public.events ADD COLUMN IF NOT EXISTS next_attempt_at timestamp with time zone;
ALTER TABLE public.events ADD COLUMN IF NOT EXISTS last_error text;

-- Rows saved before the queue existed have no next_attempt_at and would never
-- be picked up. Queue the ones that still have retry budget; keep rows that
-- already exhausted it (retry_count >= 5) as failed/dead-letter.
UPDATE public.events
SET attempts = LEAST(COALESCE(retry_count, 0), 4),
    next_attempt_at = now()
WHERE translation_status IN ('pending', 'failed')
  AND next_attempt_at IS NULL
  AND COALESCE(retry_count, 0) < 5;

UPDATE public.events
SET attempts = GREATEST(COALESCE(retry_count, 0), 5),
    next_attempt_at = NULL
WHERE translation_status = 'failed'
  AND next_attempt_at IS NULL
  AND COALESCE(retry_count, 0) >= 5;

-- Never leave the queue rows without a value.
UPDATE public.events
SET attempts = COALESCE(attempts, 0)
WHERE attempts IS NULL;

CREATE INDEX IF NOT EXISTS idx_events_translation_queue
    ON public.events (translation_status, next_attempt_at)
    WHERE translation_status IN ('pending', 'failed', 'processing');
