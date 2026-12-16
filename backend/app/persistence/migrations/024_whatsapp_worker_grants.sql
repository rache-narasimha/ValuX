-- Grant the dedicated WhatsApp worker role the exact read/insert columns
-- required by scheduled unacknowledged-assignment reminders.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'valux_whatsapp_worker') THEN
        GRANT USAGE ON SCHEMA auth, app TO valux_whatsapp_worker;
        GRANT SELECT (id, status, read_only) ON auth.users TO valux_whatsapp_worker;
        GRANT SELECT (
            id,
            task_code,
            report_key,
            report_group,
            institution_name_snapshot,
            branch,
            assigned_date,
            due_date,
            customer_name,
            assignee_user_id,
            status
        ) ON app.tasks TO valux_whatsapp_worker;
        GRANT SELECT (user_id, revision, opted_in_at, opted_out_at, phone_encrypted)
            ON app.whatsapp_contacts TO valux_whatsapp_worker;
        GRANT INSERT (id, activity_id, task_id, recipient_id, contact_revision, reminder_slot)
            ON app.whatsapp_outbox TO valux_whatsapp_worker;
        GRANT SELECT (task_id, estimated_fee, agreed_fee)
            ON app.task_payments TO valux_whatsapp_worker;
        GRANT SELECT (id, task_id, seq, event_type, actor_user_id, message, created_at)
            ON app.task_activities TO valux_whatsapp_worker;
        GRANT SELECT (task_id, updated_by_user_id, updated_at)
            ON app.report_drafts TO valux_whatsapp_worker;
    END IF;
END
$$;
