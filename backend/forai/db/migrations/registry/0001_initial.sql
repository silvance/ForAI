-- ForAI workbench registry, schema version 1.
-- Holds only what is needed to find cases and configure the application.
-- No evidence, artifact or AI content is ever stored here.

CREATE TABLE cases (
    case_uuid     TEXT PRIMARY KEY,
    case_number   TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    dir_name      TEXT NOT NULL UNIQUE,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'archived')),
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE settings (
    key           TEXT PRIMARY KEY,
    value_json    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Workbench-level audit log (case lifecycle, settings changes). Same chain format
-- as the per-case audit_log.
CREATE TABLE audit_log (
    seq               INTEGER PRIMARY KEY,
    ts                TEXT NOT NULL,
    actor_name        TEXT NOT NULL,
    actor_id          TEXT NOT NULL,
    action            TEXT NOT NULL,
    object_type       TEXT NOT NULL DEFAULT '',
    object_id         TEXT NOT NULL DEFAULT '',
    payload_json      TEXT NOT NULL DEFAULT '{}',
    software_version  TEXT NOT NULL,
    prev_hash         TEXT NOT NULL,
    entry_hash        TEXT NOT NULL
);

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
