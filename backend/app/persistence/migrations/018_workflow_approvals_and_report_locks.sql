ALTER TABLE app.tasks
    ADD COLUMN last_completed_at timestamptz,
    ADD COLUMN loan_reference_task_id uuid REFERENCES app.tasks(id),
    ADD COLUMN loan_reference_artifact_id uuid REFERENCES app.task_artifacts(id);

UPDATE app.tasks t
SET last_completed_at = GREATEST(t.completed_at, history.completed_at)
FROM (
    SELECT task_id, max(created_at) AS completed_at
    FROM app.task_activities
    WHERE event_type = 'status' AND message LIKE 'Task marked Completed%'
    GROUP BY task_id
) history
WHERE t.id = history.task_id;

UPDATE app.tasks SET last_completed_at = completed_at
WHERE last_completed_at IS NULL AND completed_at IS NOT NULL;

CREATE INDEX tasks_progress_completion_date_idx
    ON app.tasks (linked_estimation_task_id, last_completed_at DESC)
    WHERE report_group = 'progress';
CREATE INDEX tasks_recent_estimation_idx
    ON app.tasks (institution_id, last_completed_at DESC)
    WHERE report_group = 'estimation' AND status <> 'Cancelled';

CREATE TABLE app.workflow_approvals (
    id uuid PRIMARY KEY,
    source_task_id uuid NOT NULL REFERENCES app.tasks(id) ON DELETE CASCADE,
    requester_id uuid NOT NULL REFERENCES auth.users(id),
    kind text NOT NULL CHECK (kind IN ('reopen', 'revaluation', 'estimation')),
    scope_key text NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at timestamptz NOT NULL DEFAULT NOW(),
    decided_at timestamptz,
    decided_by uuid REFERENCES auth.users(id),
    decision_comment text,
    used_at timestamptz,
    CONSTRAINT workflow_approval_decision_state CHECK (
        (status = 'pending' AND decided_at IS NULL AND decided_by IS NULL AND decision_comment IS NULL)
        OR (status <> 'pending' AND decided_at IS NOT NULL AND decided_by IS NOT NULL AND decision_comment IS NOT NULL)
    ),
    CHECK (used_at IS NULL OR status = 'approved')
);

CREATE UNIQUE INDEX workflow_approvals_open_unique
    ON app.workflow_approvals (requester_id, kind, scope_key)
    WHERE status IN ('pending', 'approved') AND used_at IS NULL;
CREATE INDEX workflow_approvals_source_idx ON app.workflow_approvals (source_task_id, created_at DESC);
CREATE INDEX workflow_approvals_requester_idx ON app.workflow_approvals (requester_id, created_at DESC);
