-- ForAI case database, schema version 1.
-- One SQLite file per case. Nothing in this file references another case.
-- Conventions:
--   * Timestamps are ISO 8601 UTC text ("2026-01-31T12:34:56.123456Z").
--   * "original" columns hold values exactly as read from the source.
--   * Evidence-bearing and audit tables are append-only (enforced by triggers).

CREATE TABLE case_info (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    case_uuid         TEXT NOT NULL,
    case_number       TEXT NOT NULL,
    name              TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    examiner_name     TEXT NOT NULL DEFAULT '',
    examiner_id       TEXT NOT NULL DEFAULT '',
    organization      TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'archived')),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    created_with      TEXT NOT NULL
);

CREATE TABLE evidence_items (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_number   TEXT NOT NULL UNIQUE,
    description       TEXT NOT NULL DEFAULT '',
    item_type         TEXT NOT NULL DEFAULT '',
    notes             TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    created_by        TEXT NOT NULL
);

-- A file an examiner registered for import (an export produced by another tool).
CREATE TABLE source_files (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_item_id  INTEGER REFERENCES evidence_items(id),
    original_filename TEXT NOT NULL,
    original_path     TEXT,            -- location at registration time (path imports)
    stored_path       TEXT,            -- path relative to the case directory, when copied in
    size_bytes        INTEGER NOT NULL,
    sha256            TEXT NOT NULL,
    detected_format   TEXT NOT NULL DEFAULT '',
    detected_encoding TEXT NOT NULL DEFAULT '',
    registered_at     TEXT NOT NULL,
    registered_by     TEXT NOT NULL
);
CREATE INDEX idx_source_files_sha256 ON source_files(sha256);

CREATE TRIGGER source_files_no_delete BEFORE DELETE ON source_files
BEGIN SELECT RAISE(ABORT, 'source_files is append-only'); END;
CREATE TRIGGER source_files_identity_immutable
BEFORE UPDATE OF original_filename, original_path, size_bytes, sha256, registered_at, registered_by
ON source_files
BEGIN SELECT RAISE(ABORT, 'source file identity is immutable'); END;

-- One ingestion of one source file with one mapping.
CREATE TABLE datasets (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file_id    INTEGER NOT NULL REFERENCES source_files(id),
    evidence_item_id  INTEGER REFERENCES evidence_items(id),
    name              TEXT NOT NULL,
    importer          TEXT NOT NULL,
    importer_version  TEXT NOT NULL,
    source_tool       TEXT NOT NULL DEFAULT '',   -- examiner-declared, not verified
    source_tool_version TEXT NOT NULL DEFAULT '',
    mapping_json      TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'ingesting', 'complete', 'failed',
                                        'cancelled', 'interrupted')),
    withdrawn         INTEGER NOT NULL DEFAULT 0 CHECK (withdrawn IN (0, 1)),
    withdrawn_reason  TEXT NOT NULL DEFAULT '',
    record_count      INTEGER NOT NULL DEFAULT 0,
    warning_count     INTEGER NOT NULL DEFAULT 0,
    duplicate_count   INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    completed_at      TEXT,
    created_by        TEXT NOT NULL
);

CREATE TABLE artifacts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,   -- stable in-case reference (ART-<id>)
    dataset_id        INTEGER NOT NULL REFERENCES datasets(id),
    evidence_item_id  INTEGER REFERENCES evidence_items(id),
    source_file_id    INTEGER NOT NULL REFERENCES source_files(id),
    source_seq        INTEGER NOT NULL,     -- 0-based ordinal of the record within the dataset
    source_locator    TEXT NOT NULL,        -- e.g. "row:42", "line:17", "json:/messages/12"
    artifact_type     TEXT NOT NULL DEFAULT 'record',
    original_id       TEXT,
    original_path     TEXT,
    title             TEXT,
    actor             TEXT,
    recipients        TEXT,
    ts_utc            TEXT,                 -- normalized primary timestamp; NULL when not derivable
    ts_original       TEXT,                 -- primary timestamp exactly as it appeared
    ts_status         TEXT NOT NULL DEFAULT 'absent'
                      CHECK (ts_status IN ('explicit_offset', 'assumed_tz', 'unknown_tz',
                                           'ambiguous', 'unparsed', 'absent')),
    ts_tz             TEXT,                 -- offset or zone applied during normalization
    ts_precision      TEXT,                 -- 'date', 'minute', 'second', 'subsecond'
    original_json     TEXT NOT NULL,        -- the complete original record, values verbatim
    search_text       TEXT NOT NULL,        -- deterministic rendering used for FTS/embeddings
    record_sha256     TEXT NOT NULL,        -- hash of the canonical original record
    duplicate_of      INTEGER REFERENCES artifacts(id),
    parse_warnings    TEXT,                 -- JSON array, NULL when none
    injection_flags   TEXT,                 -- JSON array of heuristic names, NULL when none
    created_at        TEXT NOT NULL,
    UNIQUE (dataset_id, source_seq)
);
CREATE INDEX idx_artifacts_ts ON artifacts(COALESCE(ts_utc, ''), id);
CREATE INDEX idx_artifacts_type ON artifacts(artifact_type, id);
CREATE INDEX idx_artifacts_evidence ON artifacts(evidence_item_id, id);
CREATE INDEX idx_artifacts_sha ON artifacts(record_sha256);

-- Artifacts are evidence-derived records: never updated, never deleted.
-- Datasets ingested by mistake are "withdrawn" (hidden from search), not erased.
CREATE TRIGGER artifacts_no_update BEFORE UPDATE ON artifacts
BEGIN SELECT RAISE(ABORT, 'artifacts are immutable'); END;
CREATE TRIGGER artifacts_no_delete BEFORE DELETE ON artifacts
BEGIN SELECT RAISE(ABORT, 'artifacts are immutable'); END;

-- Every timestamp column mapped at import, original value preserved.
CREATE TABLE artifact_timestamps (
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    role              TEXT NOT NULL,        -- 'primary' or the source column name
    source_field      TEXT NOT NULL,
    original          TEXT NOT NULL,
    utc               TEXT,
    status            TEXT NOT NULL,
    tz                TEXT,
    precision         TEXT,
    PRIMARY KEY (artifact_id, source_field)
) WITHOUT ROWID;
CREATE INDEX idx_artifact_timestamps_utc ON artifact_timestamps(utc);

-- Full-text index over artifacts.search_text (external content, kept in sync on insert).
CREATE VIRTUAL TABLE artifacts_fts USING fts5(
    search_text,
    content = 'artifacts',
    content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER artifacts_fts_insert AFTER INSERT ON artifacts
BEGIN
    INSERT INTO artifacts_fts(rowid, search_text) VALUES (new.id, new.search_text);
END;

-- Passages of search_text used for embedding. Offsets are in characters.
CREATE TABLE chunks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    chunk_index       INTEGER NOT NULL,
    char_start        INTEGER NOT NULL,
    char_end          INTEGER NOT NULL,
    UNIQUE (artifact_id, chunk_index)
);

-- One vector index per (provider, embedding model, digest, dimensions, prefixes).
CREATE TABLE vector_indexes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    provider          TEXT NOT NULL,
    model             TEXT NOT NULL,
    model_digest      TEXT NOT NULL DEFAULT '',
    dimensions        INTEGER NOT NULL,
    document_prefix   TEXT NOT NULL DEFAULT '',
    query_prefix      TEXT NOT NULL DEFAULT '',
    file_name         TEXT NOT NULL,
    row_count         INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    UNIQUE (provider, model, model_digest, dimensions, document_prefix, query_prefix)
);

CREATE TABLE chunk_vectors (
    index_id          INTEGER NOT NULL REFERENCES vector_indexes(id),
    chunk_id          INTEGER NOT NULL REFERENCES chunks(id),
    row               INTEGER NOT NULL,     -- row in the index's vector file
    PRIMARY KEY (index_id, chunk_id),
    UNIQUE (index_id, row)
) WITHOUT ROWID;

CREATE TABLE jobs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued', 'running', 'complete', 'failed',
                                        'cancelled', 'interrupted')),
    params_json       TEXT NOT NULL DEFAULT '{}',
    checkpoint_json   TEXT NOT NULL DEFAULT '{}',
    progress_current  INTEGER NOT NULL DEFAULT 0,
    progress_total    INTEGER NOT NULL DEFAULT 0,
    message           TEXT NOT NULL DEFAULT '',
    error             TEXT NOT NULL DEFAULT '',
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    created_by        TEXT NOT NULL
);

CREATE TABLE conversations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    title             TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    created_by        TEXT NOT NULL
);

-- One row per AI-assisted operation, written once when the operation ends.
CREATE TABLE ai_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_uuid          TEXT NOT NULL UNIQUE,
    conversation_id   INTEGER REFERENCES conversations(id),
    kind              TEXT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('completed', 'cancelled', 'failed')),
    examiner_name     TEXT NOT NULL,
    examiner_id       TEXT NOT NULL,
    started_at        TEXT NOT NULL,
    finished_at       TEXT NOT NULL,
    provider          TEXT NOT NULL,
    endpoint          TEXT NOT NULL,
    model             TEXT NOT NULL,
    model_digest      TEXT NOT NULL DEFAULT '',
    model_details_json TEXT NOT NULL DEFAULT '{}',
    options_json      TEXT NOT NULL DEFAULT '{}',
    prompt_template   TEXT NOT NULL,
    prompt_template_version TEXT NOT NULL,
    question          TEXT NOT NULL,
    scope_json        TEXT NOT NULL,
    retrieval_json    TEXT NOT NULL,
    messages_json     TEXT NOT NULL,        -- the complete prompt as submitted
    response_text     TEXT NOT NULL,
    thinking_text     TEXT NOT NULL DEFAULT '',
    response_stats_json TEXT NOT NULL DEFAULT '{}',
    validation_json   TEXT NOT NULL DEFAULT '{}',
    error             TEXT NOT NULL DEFAULT '',
    software_version  TEXT NOT NULL,
    record_sha256     TEXT NOT NULL,        -- hash of the canonical run record (also in audit_log)
    audit_seq         INTEGER NOT NULL
);
CREATE INDEX idx_ai_runs_conversation ON ai_runs(conversation_id, id);

CREATE TRIGGER ai_runs_no_update BEFORE UPDATE ON ai_runs
BEGIN SELECT RAISE(ABORT, 'ai_runs are immutable'); END;
CREATE TRIGGER ai_runs_no_delete BEFORE DELETE ON ai_runs
BEGIN SELECT RAISE(ABORT, 'ai_runs are immutable'); END;

-- The exact source passages given to the model for a run.
CREATE TABLE ai_run_sources (
    run_id            INTEGER NOT NULL REFERENCES ai_runs(id),
    label             TEXT NOT NULL,        -- server-assigned, e.g. "S3"
    artifact_id       INTEGER NOT NULL REFERENCES artifacts(id),
    chunk_id          INTEGER REFERENCES chunks(id),
    char_start        INTEGER NOT NULL,
    char_end          INTEGER NOT NULL,
    rank              INTEGER NOT NULL,
    scores_json       TEXT NOT NULL DEFAULT '{}',
    passage_text      TEXT NOT NULL,        -- snapshot of what the model saw
    passage_sha256    TEXT NOT NULL,
    PRIMARY KEY (run_id, label)
) WITHOUT ROWID;

CREATE TRIGGER ai_run_sources_no_update BEFORE UPDATE ON ai_run_sources
BEGIN SELECT RAISE(ABORT, 'ai_run_sources are immutable'); END;
CREATE TRIGGER ai_run_sources_no_delete BEFORE DELETE ON ai_run_sources
BEGIN SELECT RAISE(ABORT, 'ai_run_sources are immutable'); END;

-- Examiner review decisions. Append-only; the latest row per run is current.
CREATE TABLE ai_run_reviews (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            INTEGER NOT NULL REFERENCES ai_runs(id),
    status            TEXT NOT NULL CHECK (status IN ('unreviewed', 'confirmed', 'rejected',
                                                      'needs_followup')),
    note              TEXT NOT NULL DEFAULT '',
    reviewer_name     TEXT NOT NULL,
    reviewer_id       TEXT NOT NULL,
    reviewed_at       TEXT NOT NULL
);
CREATE INDEX idx_ai_run_reviews_run ON ai_run_reviews(run_id, id);

CREATE TRIGGER ai_run_reviews_no_update BEFORE UPDATE ON ai_run_reviews
BEGIN SELECT RAISE(ABORT, 'ai_run_reviews is append-only'); END;
CREATE TRIGGER ai_run_reviews_no_delete BEFORE DELETE ON ai_run_reviews
BEGIN SELECT RAISE(ABORT, 'ai_run_reviews is append-only'); END;

-- Hash-chained audit log. entry_hash = SHA-256 over the canonical entry including prev_hash.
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
CREATE INDEX idx_audit_action ON audit_log(action, seq);

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
