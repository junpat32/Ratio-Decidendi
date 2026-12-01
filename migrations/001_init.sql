-- Ratio schema v1: users, documents, paragraphs, briefs, brief_fields
CREATE TABLE IF NOT EXISTS users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'student',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    court         TEXT NOT NULL DEFAULT '',
    citation      TEXT NOT NULL DEFAULT '',
    decided_on    DATE,
    language      TEXT NOT NULL DEFAULT 'en',
    source_type   TEXT NOT NULL DEFAULT 'notes',
    file_sha256   TEXT NOT NULL,
    numbering     TEXT NOT NULL DEFAULT 'judgment',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, file_sha256)
);

CREATE TABLE IF NOT EXISTS paragraphs (
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    para_no     INT    NOT NULL,
    label       TEXT   NOT NULL,
    text        TEXT   NOT NULL,
    numbering   TEXT   NOT NULL DEFAULT 'judgment',
    kind        TEXT   NOT NULL DEFAULT 'body',
    tsv         TEXT,  -- full-text search comes later; column reserved
    PRIMARY KEY (document_id, para_no)
);

CREATE TABLE IF NOT EXISTS briefs (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id    BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'processing',  -- processing | draft | confirmed | failed
    decision_type  TEXT NOT NULL DEFAULT 'unclear',
    dissent_present BOOLEAN NOT NULL DEFAULT FALSE,
    model          TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    error          TEXT,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS briefs_document_idx ON briefs(document_id);

CREATE TABLE IF NOT EXISTS brief_fields (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brief_id        BIGINT NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,   -- case_name, ..., issue_1, obiter_2
    value           TEXT NOT NULL DEFAULT '',
    para_no         INT,
    para_label      TEXT NOT NULL DEFAULT '',
    quote           TEXT,
    verify_status   TEXT NOT NULL DEFAULT '',
    edited_by_user  BOOLEAN NOT NULL DEFAULT FALSE,
    original_value  TEXT NOT NULL DEFAULT '',
    position        INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS brief_fields_brief_idx ON brief_fields(brief_id);
