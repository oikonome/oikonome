-- The phone gives each photo an id when it is picked and sends it with
-- every try (specs/receipts.md, "A file sent again is not a second
-- receipt"). A photo whose answer was lost can be offered again days
-- later, when equal bytes alone no longer say whether it is the same send
-- or a second purchase's; the id does.
--
-- Not unique: the upload looks for it under the pairing lock its insert
-- holds, and an index that could refuse a row would refuse a photo.
-- NULL for an older phone, the web and every receipt before this.
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS send_id UUID;

CREATE INDEX IF NOT EXISTS idx_receipts_send
    ON receipts (tenant_id, send_id) WHERE send_id IS NOT NULL;
