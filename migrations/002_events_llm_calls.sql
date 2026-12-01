-- Ratio schema v2: events (append-only usage log) and llm_calls
CREATE TABLE IF NOT EXISTS events (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    BIGINT REFERENCES users(id) ON DELETE SET NULL,
    type       TEXT NOT NULL,   -- login | upload | extraction_done | field_edit | confirm | review_view
    payload    JSONB NOT NULL DEFAULT '{}'::jsonb,
    at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_user_idx ON events(user_id);

CREATE TABLE IF NOT EXISTS llm_calls (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id      BIGINT REFERENCES documents(id) ON DELETE SET NULL,
    tokens_in        INT,
    tokens_out       INT,
    reasoning_tokens INT,
    latency_ms       INT,
    ok               BOOLEAN NOT NULL DEFAULT TRUE,
    cached           BOOLEAN NOT NULL DEFAULT FALSE,
    called_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
