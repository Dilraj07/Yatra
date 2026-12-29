-- =============================================================================
-- Migration 007: group budget, operator role, booking history, wider audit trail
-- Safe to run repeatedly.
-- =============================================================================

-- A budget for the whole group, so setting it never overwrites members' own ceilings.
ALTER TABLE trip ADD COLUMN IF NOT EXISTS group_budget_inr NUMERIC(12, 2) CHECK (group_budget_inr > 0);

-- Only site operators may publish monuments and timed-entry slots.
ALTER TABLE app_user ADD COLUMN IF NOT EXISTS is_operator BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE app_user SET is_operator = TRUE WHERE email = 'operator@asi.gov.in' AND NOT is_operator;

-- Keep rolled-back attempts as history: only one live or confirmed booking per itinerary.
ALTER TABLE booking_saga DROP CONSTRAINT IF EXISTS booking_saga_itinerary_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_booking_saga_one_active
    ON booking_saga (itinerary_id)
    WHERE state NOT IN ('ROLLED_BACK', 'FAILED');

-- Audit trail: every row knows its trip, so members only ever see their own trips.
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS trip_id BIGINT;
CREATE INDEX IF NOT EXISTS idx_audit_log_trip_time ON audit_log (trip_id, changed_at DESC);

CREATE OR REPLACE FUNCTION fn_write_audit_log()
RETURNS TRIGGER AS $$
DECLARE
    v_row  JSONB := to_jsonb(COALESCE(NEW, OLD));
    v_pk   TEXT  := COALESCE(v_row ->> TG_ARGV[0], 'unknown');
    v_trip BIGINT := (v_row ->> 'trip_id')::BIGINT;
BEGIN
    IF TG_TABLE_NAME = 'slot_hold' THEN
        SELECT i.trip_id INTO v_trip
          FROM itinerary_leg l JOIN itinerary i USING (itinerary_id)
         WHERE l.leg_id = (v_row ->> 'leg_id')::BIGINT;
    ELSIF TG_TABLE_NAME = 'saga_step' THEN
        SELECT i.trip_id INTO v_trip
          FROM booking_saga s JOIN itinerary i USING (itinerary_id)
         WHERE s.saga_id = (v_row ->> 'saga_id')::BIGINT;
    END IF;

    INSERT INTO audit_log (table_name, operation, row_pk, before_img, after_img, changed_at, trip_id)
    VALUES (
        TG_TABLE_NAME, TG_OP, v_pk,
        CASE WHEN TG_OP IN ('UPDATE', 'DELETE') THEN to_jsonb(OLD) END,
        CASE WHEN TG_OP IN ('INSERT', 'UPDATE') THEN to_jsonb(NEW) END,
        NOW(), v_trip
    );
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE
    t RECORD;
BEGIN
    FOR t IN SELECT * FROM (VALUES
        ('slot_hold', 'hold_id'), ('saga_step', 'step_id'), ('itinerary', 'itinerary_id'),
        ('vote', 'proposal_id'), ('payment', 'payment_id'), ('expense', 'expense_id')
    ) AS v(tbl, pk) LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS trg_audit_%1$s ON %1$I', t.tbl);
        EXECUTE format(
            'CREATE TRIGGER trg_audit_%1$s AFTER INSERT OR UPDATE OR DELETE ON %1$I '
            'FOR EACH ROW EXECUTE FUNCTION fn_write_audit_log(%2$L)', t.tbl, t.pk);
    END LOOP;
END;
$$;

-- Quorum counts only the newest vote on a plan, so approvals from an earlier round never carry over.
CREATE OR REPLACE FUNCTION fn_enforce_itinerary_quorum()
RETURNS TRIGGER AS $$
DECLARE
    v_member_count   INTEGER;
    v_quorum_pct     INTEGER;
    v_required_votes INTEGER;
    v_approve_votes  INTEGER;
BEGIN
    IF NEW.status IN ('APPROVED', 'CONFIRMED') THEN
        SELECT t.quorum_pct, COUNT(tm.user_id)
          INTO v_quorum_pct, v_member_count
          FROM trip t
          JOIN trip_member tm ON tm.trip_id = t.trip_id
         WHERE t.trip_id = NEW.trip_id
         GROUP BY t.quorum_pct;

        IF v_member_count IS NULL OR v_member_count = 0 THEN
            RAISE EXCEPTION 'QUORUM_NOT_MET: Trip % has no members', NEW.trip_id
                USING ERRCODE = 'P0001';
        END IF;

        v_required_votes := CEIL((v_member_count::NUMERIC * v_quorum_pct::NUMERIC) / 100.0);

        SELECT COUNT(*)
          INTO v_approve_votes
          FROM vote v
         WHERE v.choice = 'APPROVE'
           AND v.proposal_id = (SELECT MAX(p.proposal_id) FROM proposal p WHERE p.itinerary_id = NEW.itinerary_id);

        IF v_approve_votes < v_required_votes THEN
            RAISE EXCEPTION 'QUORUM_NOT_MET: Itinerary % requires % approve votes (% pct of % members), found %',
                NEW.itinerary_id, v_required_votes, v_quorum_pct, v_member_count, v_approve_votes
                USING ERRCODE = 'P0001';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- -----------------------------------------------------------------------------
-- Demo ticket inventory that never goes stale
-- -----------------------------------------------------------------------------

INSERT INTO poi (supplier_id, name, city, lat, lon, capacity_managed, description)
SELECT s.supplier_id, v.name, v.city, v.lat, v.lon, TRUE, v.description
FROM (VALUES
    ('Karnataka Heritage Trust', 'Virupaksha Temple', 'Hampi', 15.3350, 76.4600, 'Living 7th-century temple at the heart of Hampi bazaar.'),
    ('Karnataka Heritage Trust', 'Mysore Palace', 'Mysuru', 12.3052, 76.6552, 'Indo-Saracenic seat of the Wodeyars, in Mysore.'),
    ('Archaeological Survey of India (ASI)', 'City Palace Udaipur', 'Udaipur', 24.5764, 73.6835, 'Lakeside palace complex above Lake Pichola.'),
    ('Archaeological Survey of India (ASI)', 'Amber Fort', 'Jaipur', 26.9855, 75.8513, 'Hilltop Rajput fort with the Sheesh Mahal.'),
    ('Archaeological Survey of India (ASI)', 'Red Fort', 'Delhi', 28.6562, 77.2410, 'Mughal fort and World Heritage Site in Old Delhi.'),
    ('Archaeological Survey of India (ASI)', 'Golconda Fort', 'Hyderabad', 17.3833, 78.4011, 'Citadel known for its acoustics and evening views.'),
    ('Archaeological Survey of India (ASI)', 'Elephanta Caves', 'Mumbai', 18.9633, 72.9315, 'Rock-cut cave temples, an hour by ferry from the Gateway.'),
    ('Archaeological Survey of India (ASI)', 'Fort Aguada', 'Goa', 15.4920, 73.7737, '17th-century Portuguese fort and lighthouse.'),
    ('Archaeological Survey of India (ASI)', 'Sarnath Excavated Site', 'Varanasi', 25.3811, 83.0214, 'Where the Buddha first taught; Dhamek Stupa.')
) AS v(supplier, name, city, lat, lon, description)
JOIN supplier s ON s.name = v.supplier
WHERE NOT EXISTS (SELECT 1 FROM poi p WHERE p.name = v.name);

-- Days to the nearest full moon (reference: 22 Jan 2027, 12:17 UTC).
CREATE OR REPLACE FUNCTION fn_days_from_full_moon(p_day DATE)
RETURNS NUMERIC AS $$
    SELECT ABS(x - 29.530588 * ROUND(x / 29.530588))
      FROM (SELECT (EXTRACT(EPOCH FROM (p_day + TIME '15:00' - TIMESTAMP '2027-01-22 12:17')) / 86400.0)::NUMERIC AS x) d;
$$ LANGUAGE sql IMMUTABLE;

-- Publish timed-entry slots for the coming days. Safe to call again: existing windows are kept.
CREATE OR REPLACE FUNCTION fn_publish_demo_slots(p_days INTEGER)
RETURNS INTEGER AS $$
DECLARE
    v_added INTEGER;
BEGIN
    INSERT INTO capacity_slot (poi_id, circuit, entry_window, capacity_total, price_inr)
    SELECT p.poi_id, v.circuit,
           tstzrange((d.day + v.opens) AT TIME ZONE 'Asia/Kolkata', (d.day + v.closes) AT TIME ZONE 'Asia/Kolkata'),
           v.capacity, v.price
      FROM generate_series(1, p_days) AS n
     CROSS JOIN LATERAL (SELECT (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE + n AS day) d
     CROSS JOIN (VALUES
        ('Taj Mahal Night Viewing', 'Batch 1 (20:30 - 21:00)', TIME '20:30', TIME '21:00', 50, 750),
        ('Taj Mahal Night Viewing', 'Batch 2 (21:00 - 21:30)', TIME '21:00', TIME '21:30', 50, 750),
        ('Taj Mahal Night Viewing', 'Batch 3 (21:30 - 22:00)', TIME '21:30', TIME '22:00', 4, 750),
        ('Taj Mahal Night Viewing', 'Batch 4 (22:00 - 22:30)', TIME '22:00', TIME '22:30', 50, 750),
        ('Agra Fort Diwan-i-Khas Circuit', 'Morning Royal Circuit', TIME '09:00', TIME '11:30', 40, 550),
        ('Agra Fort Diwan-i-Khas Circuit', 'Sunset Rampart Circuit', TIME '16:00', TIME '18:00', 30, 550),
        ('Hampi Vittala Temple Stone Chariot Slot', 'Dawn Conservation Batch', TIME '06:30', TIME '09:00', 25, 600),
        ('Hampi Vittala Temple Stone Chariot Slot', 'Afternoon Conservation Batch', TIME '15:00', TIME '17:00', 25, 600),
        ('Virupaksha Temple', 'Morning Darshan', TIME '09:30', TIME '11:00', 60, 50),
        ('Mysore Palace', 'Morning Entry', TIME '10:00', TIME '12:00', 80, 100),
        ('City Palace Udaipur', 'Morning Entry', TIME '10:00', TIME '12:00', 60, 400),
        ('City Palace Udaipur', 'Afternoon Entry', TIME '14:30', TIME '16:30', 60, 400),
        ('Amber Fort', 'Morning Entry', TIME '09:00', TIME '11:30', 60, 200),
        ('Amber Fort', 'Afternoon Entry', TIME '15:00', TIME '17:00', 60, 200),
        ('Red Fort', 'Morning Entry', TIME '10:00', TIME '12:00', 80, 50),
        ('Golconda Fort', 'Evening Entry', TIME '15:30', TIME '17:30', 60, 25),
        ('Elephanta Caves', 'Morning Ferry Batch', TIME '10:00', TIME '13:00', 50, 40),
        ('Fort Aguada', 'Sunset Entry', TIME '16:30', TIME '18:00', 50, 50),
        ('Sarnath Excavated Site', 'Morning Entry', TIME '09:30', TIME '11:30', 60, 25)
     ) AS v(poi_name, circuit, opens, closes, capacity, price)
      JOIN poi p ON p.name = v.poi_name
        -- Night viewing runs only around the full moon, and the Taj is shut on Fridays.
     WHERE v.poi_name <> 'Taj Mahal Night Viewing'
        OR (fn_days_from_full_moon(d.day) <= 2.5 AND EXTRACT(DOW FROM d.day) <> 5)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS v_added = ROW_COUNT;
    RETURN v_added;
END;
$$ LANGUAGE plpgsql;
