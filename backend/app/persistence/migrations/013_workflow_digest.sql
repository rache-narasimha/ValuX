CREATE TABLE app.workflow_digest_runs (
    digest_date DATE PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'empty', 'failed')),
    recipient_count INTEGER NOT NULL DEFAULT 0 CHECK (recipient_count >= 0),
    due_count INTEGER NOT NULL DEFAULT 0 CHECK (due_count >= 0),
    hold_count INTEGER NOT NULL DEFAULT 0 CHECK (hold_count >= 0),
    payment_count INTEGER NOT NULL DEFAULT 0 CHECK (payment_count >= 0),
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
