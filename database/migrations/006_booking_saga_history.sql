-- =============================================================================
-- Migration 006: Preserve Append-Only Booking Saga Retry History
-- Replace UNIQUE (itinerary_id) with a partial unique index allowing at most
-- one CONFIRMED booking saga per itinerary while keeping failed/rolled-back
-- attempts and their saga_step audit rows intact.
-- =============================================================================

ALTER TABLE booking_saga DROP CONSTRAINT IF EXISTS booking_saga_itinerary_id_key;

CREATE UNIQUE INDEX IF NOT EXISTS uq_booking_saga_one_confirmed_per_itinerary
    ON booking_saga (itinerary_id)
    WHERE state = 'CONFIRMED';

CREATE INDEX IF NOT EXISTS idx_booking_saga_itinerary
    ON booking_saga (itinerary_id, saga_id DESC);
