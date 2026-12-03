-- Ratio schema v5: demo mode + feedback
CREATE TABLE IF NOT EXISTS feedback (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     BIGINT REFERENCES users(id) ON DELETE SET NULL,
    text        TEXT NOT NULL,
    page_url    TEXT NOT NULL DEFAULT '',
    document_id BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS feedback_created_idx ON feedback(created_at DESC);

-- demo user (role=demo) is created by admin seed; nothing else changes.
-- demo trainer sessions are stateless: attempts/card_state are never
-- written for role=demo, so no schema change is needed there.
