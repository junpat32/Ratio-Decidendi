-- Ratio schema v10: lecture slides (FEATURE_SLIDES)
ALTER TABLE documents ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'judgment',
    ADD COLUMN IF NOT EXISTS lecture_date DATE;

-- extracted slide items (rules, definitions, statutes, case mentions)
CREATE TABLE IF NOT EXISTS slide_items (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    item_type   TEXT NOT NULL,   -- rule | definition | statute | case
    name        TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',   -- rule elements / term meaning
    slide_no    INT NOT NULL,
    quote       TEXT NOT NULL,
    verify_status TEXT NOT NULL DEFAULT '',
    edited_by_user BOOLEAN NOT NULL DEFAULT FALSE,
    original_value TEXT NOT NULL DEFAULT '',
    position    INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS slide_items_document_idx ON slide_items(document_id);

-- slide cards reference slide_items (judgment cards reference brief_fields):
-- cue_field_id becomes nullable for slide cards
ALTER TABLE cards ALTER COLUMN cue_field_id DROP NOT NULL;
ALTER TABLE cards ADD COLUMN IF NOT EXISTS slide_item_id BIGINT;
ALTER TABLE cards ADD COLUMN IF NOT EXISTS linked_document_id BIGINT
    REFERENCES documents(id) ON DELETE SET NULL;
ALTER TABLE cards DROP CONSTRAINT IF EXISTS cards_slide_item_id_fkey;
ALTER TABLE cards ADD CONSTRAINT cards_slide_item_id_fkey
    FOREIGN KEY (slide_item_id) REFERENCES slide_items(id) ON DELETE SET NULL;

-- pre-lecture questions built from confirmed items
CREATE TABLE IF NOT EXISTS pretest_questions (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    item_id     BIGINT NOT NULL REFERENCES slide_items(id) ON DELETE CASCADE,
    question    TEXT NOT NULL,
    answer      TEXT NOT NULL,
    position    INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pretest_questions_document_idx ON pretest_questions(document_id);
