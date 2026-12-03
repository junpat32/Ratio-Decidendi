-- Ratio schema v4: card lifecycle without losing history
ALTER TABLE cards ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE;

-- Re-confirming replaces card sets but learning history must survive:
-- detach attempts from card deletion (cards are deactivated, not deleted).
ALTER TABLE attempts DROP CONSTRAINT IF EXISTS attempts_card_id_fkey;
ALTER TABLE attempts ADD CONSTRAINT attempts_card_id_fkey
    FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE NO ACTION;

-- same for card_state: box/due history stays even if a card goes inactive
ALTER TABLE card_state DROP CONSTRAINT IF EXISTS card_state_card_id_fkey;
ALTER TABLE card_state ADD CONSTRAINT card_state_card_id_fkey
    FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE NO ACTION;

-- a cue field disappearing (re-extraction replaces brief_fields rows with
-- new ids) must not take the card with it: cards can outlive their source
-- field. Deactivated cards keep history; queries join on active + brief
-- status, so a dangling reference simply never appears in a session.
ALTER TABLE cards DROP CONSTRAINT IF EXISTS cards_cue_field_id_fkey;
