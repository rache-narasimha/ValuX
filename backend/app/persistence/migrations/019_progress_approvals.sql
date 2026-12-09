ALTER TABLE app.workflow_approvals DROP CONSTRAINT workflow_approvals_kind_check;
ALTER TABLE app.workflow_approvals ADD CONSTRAINT workflow_approvals_kind_check
    CHECK (kind IN ('reopen', 'revaluation', 'estimation', 'progress'));
