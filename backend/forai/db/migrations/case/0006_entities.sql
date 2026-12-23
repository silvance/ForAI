-- Identifiers found in record text, and the examiner's identity groups.
--
-- entities / entity_mentions / entity_extractor_state / entity_model_passes are DERIVED: computed from stored
-- records by versioned patterns (source 'pattern') or suggested by a model in a recorded
-- AI run (source 'model'). They can be deleted and rebuilt, carry no triggers and are not
-- vouched for by the audit log.
--
-- identity_groups is the examiner's own record: append-only versions, like annotations.

CREATE TABLE entities (
    id                INTEGER PRIMARY KEY,
    kind              TEXT NOT NULL,        -- 'email', 'phone', 'url', 'domain', 'ipv4', ...
    value             TEXT NOT NULL,        -- normalised form used for grouping
    UNIQUE (kind, value)
);

CREATE TABLE entity_mentions (
    id                INTEGER PRIMARY KEY,
    entity_id         INTEGER NOT NULL REFERENCES entities(id),
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    char_start        INTEGER NOT NULL,     -- position in artifacts.search_text
    char_end          INTEGER NOT NULL,
    raw               TEXT NOT NULL,        -- exactly as written in the record
    source            TEXT NOT NULL CHECK (source IN ('pattern', 'model')),
    ai_run_id         INTEGER REFERENCES ai_runs(id),
    CHECK ((source = 'model') = (ai_run_id IS NOT NULL)),
    UNIQUE (artifact_id, entity_id, char_start, char_end, source)
);
CREATE INDEX idx_entity_mentions_entity ON entity_mentions(entity_id, artifact_id);

-- How far the pattern extractor has got. Records with an id above last_artifact_id have
-- not been examined; every result says how many of those are in scope.
CREATE TABLE entity_extractor_state (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    version           TEXT NOT NULL,
    last_artifact_id  INTEGER NOT NULL DEFAULT 0,
    capped_records    INTEGER NOT NULL DEFAULT 0,   -- records where the per-record limit cut the list
    updated_at        TEXT NOT NULL
);

-- Records a model has answered for when asked for names. A record without a row has not
-- been assessed by a model: asked and unanswered counts as not assessed.
CREATE TABLE entity_model_passes (
    artifact_id       INTEGER PRIMARY KEY REFERENCES artifacts(id),
    ai_run_id         INTEGER NOT NULL REFERENCES ai_runs(id),
    chars_given       INTEGER NOT NULL,     -- how much of the record's text the model saw
    chars_total       INTEGER NOT NULL
);

CREATE TABLE identity_groups (
    id                INTEGER PRIMARY KEY,
    item_uuid         TEXT NOT NULL,
    version           INTEGER NOT NULL CHECK (version >= 1),
    status            TEXT NOT NULL CHECK (status IN ('active', 'removed')),
    name              TEXT NOT NULL,
    category          TEXT NOT NULL CHECK (category IN ('person', 'organisation', 'device',
                                                        'account', 'place', 'other')),
    note              TEXT NOT NULL DEFAULT '',
    members_json      TEXT NOT NULL,        -- [{"kind": ..., "value": ...}], sorted
    reason            TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    UNIQUE (item_uuid, version)
);

CREATE TRIGGER identity_groups_no_update BEFORE UPDATE ON identity_groups
BEGIN SELECT RAISE(ABORT, 'identity_groups are append-only; write a new version'); END;
CREATE TRIGGER identity_groups_no_delete BEFORE DELETE ON identity_groups
BEGIN SELECT RAISE(ABORT, 'identity_groups are append-only'); END;

CREATE VIEW identity_groups_current AS
SELECT g.* FROM identity_groups g
WHERE g.version = (SELECT MAX(version) FROM identity_groups x WHERE x.item_uuid = g.item_uuid);
