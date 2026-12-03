-- Ratio schema v12: pretest attempts without cards
-- pre-lecture questions exist before confirmation (no cards yet);
-- their attempts log with card_id NULL.
ALTER TABLE attempts ALTER COLUMN card_id DROP NOT NULL;
ALTER TABLE attempts DROP CONSTRAINT IF EXISTS attempts_card_id_fkey;
ALTER TABLE attempts ADD CONSTRAINT attempts_card_id_fkey
    FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE SET NULL;
