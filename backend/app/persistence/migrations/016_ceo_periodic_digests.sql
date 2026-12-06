CREATE TABLE app.ceo_summary_runs (
    period_kind TEXT NOT NULL CHECK (period_kind IN ('monthly', 'yearly')),
    period_key TEXT NOT NULL CHECK (BTRIM(period_key) <> ''),
    status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
    recipient_count INTEGER NOT NULL DEFAULT 0 CHECK (recipient_count >= 0),
    total_tasks INTEGER NOT NULL DEFAULT 0 CHECK (total_tasks >= 0),
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (period_kind, period_key)
);
