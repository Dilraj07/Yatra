-- =============================================================================
-- Migration 004: Payment System Metadata, Purpose & Lifecycle Tracking
-- =============================================================================

ALTER TABLE payment ADD COLUMN IF NOT EXISTS itinerary_id BIGINT REFERENCES itinerary(itinerary_id) ON DELETE SET NULL;
ALTER TABLE payment ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT 'ITINERARY_BOOKING';
ALTER TABLE payment ADD COLUMN IF NOT EXISTS payment_method TEXT NOT NULL DEFAULT 'RAZORPAY';
ALTER TABLE payment ADD COLUMN IF NOT EXISTS signature TEXT;
ALTER TABLE payment ADD COLUMN IF NOT EXISTS currency VARCHAR(3) NOT NULL DEFAULT 'INR';
ALTER TABLE payment ADD COLUMN IF NOT EXISTS metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE payment ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS idx_payment_trip_status ON payment(trip_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_payment_itinerary ON payment(itinerary_id) WHERE itinerary_id IS NOT NULL;
