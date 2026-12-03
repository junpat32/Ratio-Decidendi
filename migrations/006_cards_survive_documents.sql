-- Ratio schema v6: cards outlive their documents
-- Deleting a document nulls cards.document_id (they are marked inactive by
-- the delete route) so attempts and events survive for metrics.
ALTER TABLE cards ALTER COLUMN document_id DROP NOT NULL;
ALTER TABLE cards DROP CONSTRAINT IF EXISTS cards_document_id_fkey;
ALTER TABLE cards ADD CONSTRAINT cards_document_id_fkey
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE SET NULL;
