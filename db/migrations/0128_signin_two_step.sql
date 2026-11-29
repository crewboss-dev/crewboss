-- #991: two-step sign-in. A person with a passkey and no password (the transitional path) gets a restricted session whose only job is
-- "choose a password"; it needs its own kind.
ALTER TABLE web_sessions DROP CONSTRAINT IF EXISTS web_sessions_enrol_kind_check;
ALTER TABLE web_sessions ADD CONSTRAINT web_sessions_enrol_kind_check CHECK (enrol_kind IS NULL OR enrol_kind IN ('password', 'recovery', 'passkey'));
