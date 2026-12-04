-- Ratio schema v14: case map (FEATURE_CASE_MAP)
CREATE TABLE IF NOT EXISTS case_links (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    from_document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    to_document_id   BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    relation         TEXT NOT NULL DEFAULT 'cites',
    status           TEXT NOT NULL DEFAULT 'suggested',
    evidence_para_no INT,
    evidence_quote   TEXT,
    note             TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, from_document_id, to_document_id)
);
CREATE INDEX IF NOT EXISTS case_links_user_idx ON case_links(user_id);
CREATE INDEX IF NOT EXISTS case_links_from_idx ON case_links(from_document_id);
