-- Communications: reading the records of a dataset as conversations.
--
-- comm_profiles is the examiner's own record: which fields of a dataset hold the sender,
-- the recipients, a thread identifier, the message text and an attachment. Append-only
-- versions, like annotations and identity groups.
--
-- Everything else here is DERIVED from stored records by versioned code under the
-- current profile. It can be deleted and rebuilt, carries no triggers and is not vouched
-- for by the audit log. A conversation summary is not stored here at all: it is an AI
-- run (ai_runs, kind 'conversation_summary').

CREATE TABLE comm_profiles (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id            INTEGER NOT NULL REFERENCES datasets(id),
    version               INTEGER NOT NULL CHECK (version >= 1),
    status                TEXT NOT NULL CHECK (status IN ('active', 'removed')),
    sender_field          TEXT NOT NULL DEFAULT '',
    recipients_field      TEXT NOT NULL DEFAULT '',
    recipients_separator  TEXT NOT NULL DEFAULT '',   -- '' = the whole value is one recipient
    thread_field          TEXT NOT NULL DEFAULT '',
    body_field            TEXT NOT NULL DEFAULT '',
    attachment_field      TEXT NOT NULL DEFAULT '',
    reason                TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL,
    created_by_name       TEXT NOT NULL,
    created_by_id         TEXT NOT NULL,
    content_sha256        TEXT NOT NULL,
    UNIQUE (dataset_id, version)
);

CREATE TRIGGER comm_profiles_no_update BEFORE UPDATE ON comm_profiles
BEGIN SELECT RAISE(ABORT, 'comm_profiles are append-only; write a new version'); END;
CREATE TRIGGER comm_profiles_no_delete BEFORE DELETE ON comm_profiles
BEGIN SELECT RAISE(ABORT, 'comm_profiles are append-only'); END;

CREATE VIEW comm_profiles_current AS
SELECT p.* FROM comm_profiles p
WHERE p.version = (SELECT MAX(version) FROM comm_profiles x WHERE x.dataset_id = p.dataset_id);

-- How far the derivation has got for a dataset, and under which profile and code version.
CREATE TABLE comm_dataset_state (
    dataset_id        INTEGER PRIMARY KEY REFERENCES datasets(id),
    profile_version   INTEGER NOT NULL,
    deriver_version   TEXT NOT NULL,
    last_artifact_id  INTEGER NOT NULL DEFAULT 0,
    complete          INTEGER NOT NULL DEFAULT 0 CHECK (complete IN (0, 1)),
    cut_values        INTEGER NOT NULL DEFAULT 0,   -- records with a participant value cut or a list capped
    unreadable        INTEGER NOT NULL DEFAULT 0,   -- records whose stored original could not be read as fields
    updated_at        TEXT NOT NULL
);

-- A participant is a sender or recipient value exactly as written (white space collapsed).
-- Two spellings are two participants; nothing is merged.
CREATE TABLE comm_participants (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL UNIQUE
);

-- A conversation inside one dataset. basis says what holds its messages together:
-- 'thread_field'  the source gives them the same thread identifier;
-- 'participants'  the source gives none, and they have the same set of participants.
CREATE TABLE comm_threads (
    id                INTEGER PRIMARY KEY,
    dataset_id        INTEGER NOT NULL REFERENCES datasets(id),
    basis             TEXT NOT NULL CHECK (basis IN ('thread_field', 'participants')),
    thread_key        TEXT NOT NULL,
    label             TEXT NOT NULL,
    UNIQUE (dataset_id, basis, thread_key)
);

CREATE TABLE comm_messages (
    artifact_id       INTEGER PRIMARY KEY REFERENCES artifacts(id),
    dataset_id        INTEGER NOT NULL REFERENCES datasets(id),
    thread_id         INTEGER REFERENCES comm_threads(id),   -- NULL: no thread identifier and no participant
    sender_id         INTEGER REFERENCES comm_participants(id),
    has_attachment    INTEGER NOT NULL DEFAULT 0 CHECK (has_attachment IN (0, 1))
);
CREATE INDEX idx_comm_messages_thread ON comm_messages(thread_id, artifact_id);
CREATE INDEX idx_comm_messages_dataset ON comm_messages(dataset_id, artifact_id);

CREATE TABLE comm_message_participants (
    artifact_id       INTEGER NOT NULL REFERENCES comm_messages(artifact_id),
    participant_id    INTEGER NOT NULL REFERENCES comm_participants(id),
    role              TEXT NOT NULL CHECK (role IN ('sender', 'recipient')),
    position          INTEGER NOT NULL DEFAULT 0,   -- order among the recipients as written
    PRIMARY KEY (artifact_id, role, participant_id)
) WITHOUT ROWID;
CREATE INDEX idx_comm_mp_participant ON comm_message_participants(participant_id, artifact_id);

CREATE TABLE comm_thread_participants (
    thread_id         INTEGER NOT NULL REFERENCES comm_threads(id),
    participant_id    INTEGER NOT NULL REFERENCES comm_participants(id),
    PRIMARY KEY (thread_id, participant_id)
) WITHOUT ROWID;
CREATE INDEX idx_comm_tp_participant ON comm_thread_participants(participant_id, thread_id);
