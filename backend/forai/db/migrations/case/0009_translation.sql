-- Translations of one field of one record into one language.
--
-- One row per VERSION. A version is either what a model returned (origin 'model', tied
-- to the AI run that produced it) or what the examiner wrote (origin 'examiner': a
-- correction, a translation of their own, or a withdrawal). Nothing is updated: the
-- earlier versions stay, and the original text is never stored here - it stays in
-- artifacts.original_json, and source_sha256 says which text a version translates.
CREATE TABLE translations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    field             TEXT NOT NULL,          -- name of the stored field that was translated
    target_language   TEXT NOT NULL,          -- as the examiner named it
    version           INTEGER NOT NULL CHECK (version >= 1),
    origin            TEXT NOT NULL CHECK (origin IN ('model', 'examiner')),
    status            TEXT NOT NULL CHECK (status IN ('active', 'withdrawn')),
    text              TEXT NOT NULL,
    source_sha256     TEXT NOT NULL,          -- of the field's text, as translated
    source_chars      INTEGER NOT NULL,       -- length of that text
    chars_given       INTEGER NOT NULL,       -- how much of it a model was given (0: examiner)
    source_language   TEXT NOT NULL DEFAULT '',   -- a model's guess, or the examiner's statement
    provider          TEXT NOT NULL DEFAULT '',   -- which translation provider (origin 'model')
    ai_run_id         INTEGER REFERENCES ai_runs(id),
    checks_json       TEXT NOT NULL DEFAULT '{}', -- what the server-side checks found
    note              TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    UNIQUE (artifact_id, field, target_language, version),
    CHECK ((origin = 'model') = (ai_run_id IS NOT NULL))
);
CREATE INDEX idx_translations_run ON translations(ai_run_id);

CREATE TRIGGER translations_no_update BEFORE UPDATE ON translations
BEGIN SELECT RAISE(ABORT, 'translations are append-only; write a new version'); END;
CREATE TRIGGER translations_no_delete BEFORE DELETE ON translations
BEGIN SELECT RAISE(ABORT, 'translations are append-only; write a new version'); END;

CREATE VIEW translations_current AS
SELECT t.* FROM translations t
WHERE t.version = (SELECT MAX(version) FROM translations x
                   WHERE x.artifact_id = t.artifact_id AND x.field = t.field
                     AND x.target_language = t.target_language);

-- DERIVED: which writing systems the letters of each record's text belong to, counted by
-- versioned code (forai/translation/detect.py). Rebuilt when that version changes; not
-- vouched for by the audit log. A record without letters has no row here.
CREATE TABLE artifact_scripts (
    artifact_id  INTEGER NOT NULL REFERENCES artifacts(id),
    script       TEXT NOT NULL,
    letters      INTEGER NOT NULL,
    PRIMARY KEY (artifact_id, script)
) WITHOUT ROWID;
CREATE INDEX idx_artifact_scripts_script ON artifact_scripts(script, artifact_id);

CREATE TABLE script_detector_state (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    version           TEXT NOT NULL,
    last_artifact_id  INTEGER NOT NULL,
    updated_at        TEXT NOT NULL
);
