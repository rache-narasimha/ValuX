ALTER TABLE app.whatsapp_outbox
    ADD COLUMN IF NOT EXISTS reminder_slot TEXT NOT NULL DEFAULT '';

ALTER TABLE app.whatsapp_outbox
    DROP CONSTRAINT IF EXISTS whatsapp_outbox_activity_id_recipient_id_key;

CREATE UNIQUE INDEX IF NOT EXISTS whatsapp_outbox_activity_recipient_slot_uidx
    ON app.whatsapp_outbox (activity_id, recipient_id, reminder_slot);
