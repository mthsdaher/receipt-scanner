-- TaxTrail Phase 1: structured extraction (items, taxes, confidence).
-- Backward compatible: existing receipts keep working, new columns nullable.

ALTER TABLE receipts ADD COLUMN IF NOT EXISTS store_name VARCHAR(255);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS subtotal DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS tax DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS hst DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS gst DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS pst DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS qst DECIMAL(12, 2);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS payment_method VARCHAR(100);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'CAD';
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS extraction_engine VARCHAR(50);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS extraction_confidence DECIMAL(4, 3);
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS extraction_status VARCHAR(30)
    CHECK (extraction_status IN ('ok', 'needs_review'));
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS extraction_json JSONB;

CREATE TABLE IF NOT EXISTS receipt_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_id UUID NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    description VARCHAR(500) NOT NULL,
    quantity DECIMAL(10, 3) NOT NULL DEFAULT 1,
    unit_price DECIMAL(12, 2),
    line_total DECIMAL(12, 2),
    confidence DECIMAL(4, 3),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_receipt_items_receipt_id ON receipt_items(receipt_id);
CREATE INDEX IF NOT EXISTS idx_receipts_extraction_status ON receipts(extraction_status);
