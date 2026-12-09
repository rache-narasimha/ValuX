ALTER TABLE app.workflow_approvals
    ADD COLUMN decision_seen_at timestamptz,
    ADD COLUMN result_task_id uuid REFERENCES app.tasks(id) ON DELETE SET NULL;

UPDATE app.workflow_approvals r SET result_task_id = t.id
FROM app.task_activities a JOIN app.tasks t ON a.message = 'CEO exception used to create ' || t.task_code || '.'
WHERE a.task_id = r.source_task_id AND a.details->>'approvalId' = r.id::text AND r.used_at IS NOT NULL;

UPDATE app.workflow_approvals r SET decision_seen_at = n.read_at
FROM app.notifications n JOIN app.task_activities a ON a.id = n.activity_id
WHERE n.event_type = 'approval_decision' AND n.recipient_user_id = r.requester_id
  AND a.details->>'approvalId' = r.id::text AND n.read_at IS NOT NULL;
