-- Ratio schema v8: grounded key elements of the ratio for AI grading
CREATE TABLE IF NOT EXISTS ratio_elements (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    quote       TEXT NOT NULL,
    verified    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ratio_elements_document_idx ON ratio_elements(document_id);

-- grading decisions for metrics: ai_decision vs her override
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS ai_decision BOOLEAN;
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS final_decision BOOLEAN;
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS overridden BOOLEAN NOT NULL DEFAULT FALSE;
