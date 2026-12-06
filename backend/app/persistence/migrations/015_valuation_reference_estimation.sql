ALTER TABLE app.tasks
    ADD COLUMN reference_estimation_task_id UUID REFERENCES app.tasks(id) ON DELETE RESTRICT,
    ADD COLUMN reference_estimation_snapshot_id UUID,
    ADD CONSTRAINT tasks_reference_estimation_snapshot_owner
        FOREIGN KEY (reference_estimation_snapshot_id, reference_estimation_task_id)
        REFERENCES app.estimation_snapshots(id, estimation_task_id) ON DELETE RESTRICT,
    ADD CONSTRAINT tasks_reference_estimation_check CHECK (
        (reference_estimation_task_id IS NULL) = (reference_estimation_snapshot_id IS NULL)
        AND (
            reference_estimation_task_id IS NULL
            OR (report_group = 'valuation' AND report_key = 'valuation-general')
        )
    );

CREATE INDEX tasks_reference_estimation_idx
    ON app.tasks(reference_estimation_task_id)
    WHERE reference_estimation_task_id IS NOT NULL;
