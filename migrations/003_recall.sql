-- Ratio schema v3: case recall trainer
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS short_name TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS subject   TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS topic     TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS subject_settings (
    user_id   BIGINT REFERENCES users(id) ON DELETE CASCADE,
    subject   TEXT NOT NULL,
    exam_date DATE,
    PRIMARY KEY (user_id, subject)
);

-- Cards reference brief_fields (never copies): edits to a brief update its cards.
CREATE TABLE IF NOT EXISTS cards (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id    BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    type           TEXT NOT NULL,  -- principle_to_case | facts_to_case | issue_to_case | case_to_principle
    cue_field_id   BIGINT NOT NULL REFERENCES brief_fields(id) ON DELETE CASCADE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, type, cue_field_id)
);
CREATE INDEX IF NOT EXISTS cards_document_idx ON cards(document_id);

CREATE TABLE IF NOT EXISTS card_state (
    user_id          BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    card_id          BIGINT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    box              INT NOT NULL DEFAULT 1 CHECK (box BETWEEN 1 AND 5),
    due_on           DATE NOT NULL DEFAULT CURRENT_DATE,
    last_reviewed_at TIMESTAMPTZ,
    PRIMARY KEY (user_id, card_id)
);
CREATE INDEX IF NOT EXISTS card_state_due_idx ON card_state(user_id, due_on);

CREATE TABLE IF NOT EXISTS attempts (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    card_id      BIGINT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    typed_answer TEXT NOT NULL DEFAULT '',
    correct      BOOLEAN NOT NULL,
    hints_used   INT NOT NULL DEFAULT 0,
    latency_ms   INT,
    first_attempt BOOLEAN NOT NULL DEFAULT TRUE  -- first attempt at this card ever
);
CREATE INDEX IF NOT EXISTS attempts_user_idx ON attempts(user_id, at);
