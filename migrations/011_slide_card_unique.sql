-- Ratio schema v11: slide cards upsert on re-confirm
-- deduplicate any existing duplicate slide cards first (order matters:
-- the unique constraint below would otherwise fail on old rows)
DELETE FROM cards a USING cards b
WHERE a.slide_item_id IS NOT NULL
  AND a.document_id = b.document_id AND a.type = b.type
  AND a.slide_item_id = b.slide_item_id AND a.id > b.id;

ALTER TABLE cards DROP CONSTRAINT IF EXISTS uq_slide_card;
ALTER TABLE cards ADD CONSTRAINT uq_slide_card UNIQUE (document_id, type, slide_item_id);
-- judgment cards (slide_item_id NULL) are unaffected: NULLs never conflict.
