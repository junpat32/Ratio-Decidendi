-- Ratio schema v9: confidence + calibration
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS confidence TEXT
    CHECK (confidence IN ('guess', 'unsure', 'sure') OR confidence IS NULL);
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS overconfident BOOLEAN NOT NULL DEFAULT FALSE;
