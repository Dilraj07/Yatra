-- Older group-origin trips have both the original group and an automatic trip chat.
-- Merge only automatic companions whose audience exactly matches the original.
DO $$
DECLARE
    pair RECORD;
BEGIN
    FOR pair IN
        SELECT original.conversation_id AS original_id,
               companion.conversation_id AS companion_id,
               companion.updated_at AS companion_updated_at
        FROM chat_conversation companion
        JOIN chat_conversation original ON original.trip_id = companion.trip_id
        WHERE companion.kind = 'TRIP_GROUP'
          AND companion.description = 'Trip collaboration group & AI operations channel'
          AND companion.avatar_url = ''
          AND companion.agent_enabled AND companion.agent_mode = 'ACTIVE'
          AND companion.retention_days = 365
          AND original.kind = 'GROUP'
          AND (
              original.conversation_id < companion.conversation_id
              OR (
                  lower(btrim(original.title)) = lower(btrim(companion.title))
                  AND EXISTS (
                      SELECT 1 FROM chat_message receipt
                      WHERE receipt.conversation_id = companion.conversation_id
                        AND receipt.agent_metadata_json->>'classification' = 'PAYMENT_CONFIRMED'
                  )
              )
          )
          AND NOT EXISTS (
              SELECT 1 FROM chat_conversation other
              WHERE other.trip_id = companion.trip_id
                AND other.conversation_id NOT IN (original.conversation_id, companion.conversation_id)
          )
        FOR UPDATE OF original, companion
    LOOP
        IF ARRAY(
            SELECT user_id FROM chat_member WHERE conversation_id = pair.original_id ORDER BY user_id
        ) IS DISTINCT FROM ARRAY(
            SELECT user_id FROM chat_member WHERE conversation_id = pair.companion_id ORDER BY user_id
        ) OR EXISTS (
            SELECT 1 FROM chat_message m
            WHERE m.conversation_id = pair.companion_id
              AND NOT (
                  m.sender_type = 'AGENT' AND m.sender_id IS NULL
                  AND (COALESCE(m.agent_metadata_json->>'classification', '') = 'PAYMENT_CONFIRMED'
                       OR (m.message_type = 'TEXT' AND m.body LIKE 'Welcome to %. Coordinate plans,%'))
              )
        ) OR EXISTS (SELECT 1 FROM chat_membership_event WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_invitation WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_attachment WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_task WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_agent_audit WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_notification WHERE conversation_id = pair.companion_id)
          OR EXISTS (SELECT 1 FROM chat_plan_action WHERE conversation_id = pair.companion_id)
        THEN
            CONTINUE;
        END IF;

        UPDATE chat_message
        SET conversation_id = pair.original_id
        WHERE conversation_id = pair.companion_id;

        UPDATE chat_message_pin
        SET conversation_id = pair.original_id
        WHERE conversation_id = pair.companion_id;

        DELETE FROM chat_conversation WHERE conversation_id = pair.companion_id;
        UPDATE chat_conversation
        SET kind = 'TRIP_GROUP', updated_at = GREATEST(updated_at, pair.companion_updated_at)
        WHERE conversation_id = pair.original_id;
    END LOOP;
END $$;
