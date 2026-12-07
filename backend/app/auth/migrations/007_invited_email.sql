ALTER TABLE auth.users
    ADD COLUMN IF NOT EXISTS invited_email TEXT,
    ADD COLUMN IF NOT EXISTS invited_email_sent_at TIMESTAMPTZ;
