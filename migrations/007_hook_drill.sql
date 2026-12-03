-- Ratio schema v7: my hook + drill attempts
ALTER TABLE documents ADD COLUMN IF NOT EXISTS my_hook TEXT NOT NULL DEFAULT '';

-- drill attempts: logged, never scheduled, excluded from first-attempt metrics
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'review';
