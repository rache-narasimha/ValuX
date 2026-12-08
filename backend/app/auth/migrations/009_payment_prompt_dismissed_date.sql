ALTER TABLE auth.users ADD COLUMN IF NOT EXISTS payment_prompt_dismissed_date DATE;
