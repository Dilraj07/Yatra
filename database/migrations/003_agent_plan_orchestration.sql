-- =============================================================================
-- Migration 003: Plan-Driven Chat Agent Orchestration (Spots, Tickets, Voting)
-- =============================================================================

CREATE TABLE IF NOT EXISTS chat_plan_action (
    action_id            BIGSERIAL PRIMARY KEY,
    conversation_id      BIGINT NOT NULL REFERENCES chat_conversation(conversation_id) ON DELETE CASCADE,
    source_message_id    BIGINT REFERENCES chat_message(message_id) ON DELETE SET NULL,
    trip_id              BIGINT NOT NULL REFERENCES trip(trip_id) ON DELETE CASCADE,
    itinerary_id         BIGINT REFERENCES itinerary(itinerary_id) ON DELETE SET NULL,
    target_leg_id        BIGINT REFERENCES itinerary_leg(leg_id) ON DELETE SET NULL,
    poi_id               BIGINT REFERENCES poi(poi_id) ON DELETE SET NULL,
    slot_id              BIGINT REFERENCES capacity_slot(slot_id) ON DELETE SET NULL,
    hold_id              BIGINT REFERENCES slot_hold(hold_id) ON DELETE SET NULL,
    proposal_id          BIGINT REFERENCES proposal(proposal_id) ON DELETE SET NULL,
    action_type          TEXT NOT NULL CHECK (
                             action_type IN (
                                 'DRAFT_FULL_PLAN',
                                 'ADD_SPOT',
                                 'REMOVE_SPOT',
                                 'RESCHEDULE_SPOT',
                                 'CHANGE_TRANSPORT',
                                 'HOLD_TICKETS',
                                 'RELEASE_TICKETS',
                                 'START_APPROVAL',
                                 'FINALIZE_APPROVAL'
                             )
                         ),
    title                TEXT NOT NULL,
    summary              TEXT NOT NULL DEFAULT '',
    payload_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status               TEXT NOT NULL DEFAULT 'PENDING_CONFIRMATION'
                         CHECK (status IN ('PENDING_CONFIRMATION', 'APPLIED', 'REJECTED', 'FAILED')),
    requested_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
    decided_by_user_id   BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
    decided_at           TIMESTAMPTZ,
    error_message        TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_chat_plan_action_conv_status
    ON chat_plan_action(conversation_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_chat_plan_action_msg
    ON chat_plan_action(source_message_id)
    WHERE source_message_id IS NOT NULL;

DO $$
BEGIN
    ALTER TABLE chat_plan_action DROP CONSTRAINT IF EXISTS chat_plan_action_action_type_check;
    ALTER TABLE chat_plan_action ADD CONSTRAINT chat_plan_action_action_type_check CHECK (
        action_type IN (
            'DRAFT_FULL_PLAN',
            'ADD_SPOT',
            'REMOVE_SPOT',
            'RESCHEDULE_SPOT',
            'CHANGE_TRANSPORT',
            'HOLD_TICKETS',
            'RELEASE_TICKETS',
            'START_APPROVAL',
            'FINALIZE_APPROVAL'
        )
    );
EXCEPTION WHEN OTHERS THEN
    NULL;
END $$;
