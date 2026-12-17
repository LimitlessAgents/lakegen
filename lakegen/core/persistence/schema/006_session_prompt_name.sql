-- Where the session publishes its system prompt in the Phoenix prompt registry.
-- NULL keeps the current default (``lakegen-system``). An explicit "no prompt
-- registry" choice is stored as the empty string, because NULL already means
-- "use the default" and the two must stay distinguishable across restarts.
ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS prompt_name TEXT;
