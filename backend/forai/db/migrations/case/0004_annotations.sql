-- The examiner's own records: bookmarks, notes and findings.
--
-- Nothing here is updated in place. An edit writes a new version of the item; the current
-- state of an item is its highest version. Each version's content hash is also written to
-- the audit log, and case verification recomputes it from the row.

CREATE TABLE annotations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    item_uuid         TEXT NOT NULL,          -- the same for every version of one item
    version           INTEGER NOT NULL CHECK (version >= 1),
    kind              TEXT NOT NULL CHECK (kind IN ('bookmark', 'note', 'finding')),
    status            TEXT NOT NULL
                      CHECK (status IN ('active', 'removed', 'draft', 'confirmed', 'withdrawn')),
    title             TEXT NOT NULL DEFAULT '',
    body              TEXT NOT NULL DEFAULT '',
    tags_json         TEXT NOT NULL DEFAULT '[]',
    links_json        TEXT NOT NULL DEFAULT '[]',   -- what annotation_links holds, with quotations
    origin            TEXT NOT NULL DEFAULT 'examiner'
                      CHECK (origin IN ('examiner', 'ai_assisted')),
    reason            TEXT NOT NULL DEFAULT '',     -- why this version was written
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    UNIQUE (item_uuid, version)
);
CREATE INDEX idx_annotations_kind ON annotations(kind, id);

CREATE TRIGGER annotations_no_update BEFORE UPDATE ON annotations
BEGIN SELECT RAISE(ABORT, 'annotations is append-only'); END;
CREATE TRIGGER annotations_no_delete BEFORE DELETE ON annotations
BEGIN SELECT RAISE(ABORT, 'annotations is append-only'); END;

-- One row per record or AI run a version refers to, for look-ups in both directions.
CREATE TABLE annotation_links (
    annotation_id     INTEGER NOT NULL REFERENCES annotations(id),
    target_type       TEXT NOT NULL CHECK (target_type IN ('artifact', 'ai_run')),
    target_id         INTEGER NOT NULL,
    PRIMARY KEY (annotation_id, target_type, target_id)
) WITHOUT ROWID;
CREATE INDEX idx_annotation_links_target ON annotation_links(target_type, target_id);

CREATE TRIGGER annotation_links_no_update BEFORE UPDATE ON annotation_links
BEGIN SELECT RAISE(ABORT, 'annotation_links is append-only'); END;
CREATE TRIGGER annotation_links_no_delete BEFORE DELETE ON annotation_links
BEGIN SELECT RAISE(ABORT, 'annotation_links is append-only'); END;

-- The current version of every item.
CREATE VIEW annotations_current AS
    SELECT a.* FROM annotations a
    WHERE a.version = (SELECT MAX(b.version) FROM annotations b WHERE b.item_uuid = a.item_uuid);
