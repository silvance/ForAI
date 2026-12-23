-- Triage: in which order to read records, with a criterion the examiner wrote in mind.
--
-- triage_criteria and triage_decisions are the examiner's own records: append-only
-- versions, like annotations. triage_assessments holds what a model returned for a
-- record and what passed the server's checks; each row comes from one recorded AI run
-- (ai_runs, kind 'triage') and is never changed, so that case verification can compare
-- it with that run.
--
-- A rating is a suggestion for the order of reading. Nothing here removes a record from
-- search, browsing, the timeline or any other view, and a record without a rating is
-- "not assessed", which is not a rating.

CREATE TABLE triage_criteria (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    item_uuid         TEXT NOT NULL,
    version           INTEGER NOT NULL CHECK (version >= 1),
    status            TEXT NOT NULL CHECK (status IN ('active', 'removed')),
    name              TEXT NOT NULL,
    description       TEXT NOT NULL,        -- what the examiner is looking for; given to the model
    wording_sha256    TEXT NOT NULL,        -- hash of description: ratings belong to a wording
    reason            TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    UNIQUE (item_uuid, version)
);

CREATE TRIGGER triage_criteria_no_update BEFORE UPDATE ON triage_criteria
BEGIN SELECT RAISE(ABORT, 'triage_criteria are append-only; write a new version'); END;
CREATE TRIGGER triage_criteria_no_delete BEFORE DELETE ON triage_criteria
BEGIN SELECT RAISE(ABORT, 'triage_criteria are append-only'); END;

CREATE VIEW triage_criteria_current AS
SELECT c.* FROM triage_criteria c
WHERE c.version = (SELECT MAX(version) FROM triage_criteria x WHERE x.item_uuid = c.item_uuid);

-- One rating of one record under one wording of one criterion, as kept from an AI run.
CREATE TABLE triage_assessments (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    criteria_uuid     TEXT NOT NULL,
    wording_sha256    TEXT NOT NULL,
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    ai_run_id         INTEGER NOT NULL REFERENCES ai_runs(id),
    priority          TEXT NOT NULL CHECK (priority IN ('high', 'medium', 'low')),
    reason            TEXT NOT NULL,        -- the model's words
    quote             TEXT NOT NULL DEFAULT '',   -- kept only when it stands in the record
    quote_status      TEXT NOT NULL CHECK (quote_status IN ('found', 'not_found', 'none')),
    chars_given       INTEGER NOT NULL,     -- how much of the record's text the model saw
    chars_total       INTEGER NOT NULL,
    UNIQUE (criteria_uuid, wording_sha256, artifact_id)
);
CREATE INDEX idx_triage_assessments_run ON triage_assessments(ai_run_id);
CREATE INDEX idx_triage_assessments_artifact ON triage_assessments(artifact_id);

CREATE TRIGGER triage_assessments_no_update BEFORE UPDATE ON triage_assessments
BEGIN SELECT RAISE(ABORT, 'triage_assessments are append-only'); END;
CREATE TRIGGER triage_assessments_no_delete BEFORE DELETE ON triage_assessments
BEGIN SELECT RAISE(ABORT, 'triage_assessments are append-only'); END;

-- The examiner's decision about one record under one criterion. 'undecided' withdraws
-- an earlier decision; the earlier versions stay.
CREATE TABLE triage_decisions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    criteria_uuid     TEXT NOT NULL,
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    version           INTEGER NOT NULL CHECK (version >= 1),
    decision          TEXT NOT NULL CHECK (decision IN ('relevant', 'not_relevant', 'follow_up',
                                                        'undecided')),
    note              TEXT NOT NULL DEFAULT '',
    criteria_version  INTEGER NOT NULL,     -- the version of the criterion it was decided under
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    UNIQUE (criteria_uuid, artifact_id, version)
);
CREATE INDEX idx_triage_decisions_artifact ON triage_decisions(artifact_id);

CREATE TRIGGER triage_decisions_no_update BEFORE UPDATE ON triage_decisions
BEGIN SELECT RAISE(ABORT, 'triage_decisions are append-only; write a new version'); END;
CREATE TRIGGER triage_decisions_no_delete BEFORE DELETE ON triage_decisions
BEGIN SELECT RAISE(ABORT, 'triage_decisions are append-only'); END;

CREATE VIEW triage_decisions_current AS
SELECT d.* FROM triage_decisions d
WHERE d.version = (SELECT MAX(version) FROM triage_decisions x
                   WHERE x.criteria_uuid = d.criteria_uuid AND x.artifact_id = d.artifact_id);
