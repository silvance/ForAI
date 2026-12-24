-- Registry schema version 2: local accounts, for use by several examiners (D-34).
-- Used only when accounts are switched on in the start-up configuration.

CREATE TABLE accounts (
    id                    INTEGER PRIMARY KEY,
    username              TEXT NOT NULL UNIQUE,      -- the sign-in name, lower case
    examiner_name         TEXT NOT NULL,             -- written into every log entry
    examiner_id           TEXT NOT NULL UNIQUE,      -- written into every log entry; never changes
    organization          TEXT NOT NULL DEFAULT '',
    role                  TEXT NOT NULL CHECK (role IN ('administrator', 'examiner')),
    disabled              INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    must_change_password  INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
    password_json         TEXT NOT NULL,             -- scheme, parameters, salt and hash; never the password
    created_at            TEXT NOT NULL,
    created_by            TEXT NOT NULL,             -- examiner identifier, or 'first account'
    updated_at            TEXT NOT NULL
);

-- An account is disabled, never deleted: log entries keep the person they name.
CREATE TRIGGER accounts_no_delete BEFORE DELETE ON accounts
BEGIN SELECT RAISE(ABORT, 'an account is disabled, never deleted'); END;

-- Who an account is does not change: its log entries would name someone else.
CREATE TRIGGER accounts_identity_fixed BEFORE UPDATE ON accounts
WHEN NEW.id != OLD.id OR NEW.username != OLD.username OR NEW.examiner_id != OLD.examiner_id
BEGIN SELECT RAISE(ABORT, 'the sign-in name and the examiner identifier of an account never change'); END;
