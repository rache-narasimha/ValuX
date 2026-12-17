ALTER TABLE app.tasks
    DROP CONSTRAINT tasks_revaluation_link_check,
    ADD CONSTRAINT tasks_revaluation_link_check CHECK (
        (linked_valuation_task_id IS NULL OR report_group = 'revaluation')
        AND (linked_valuation_artifact_id IS NULL OR linked_valuation_task_id IS NOT NULL)
        AND (report_group <> 'revaluation' OR report_key IN ('valuation-general', 'valuation-agricultural'))
    );
