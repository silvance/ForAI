-- Reports: what the examiner issued, as it was assembled. A report is stored once and never
-- changed; the files written from it (HTML, DOCX, CSV, JSON) are renderings of content_json.

CREATE TABLE reports (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    report_uuid       TEXT NOT NULL UNIQUE,
    title             TEXT NOT NULL,
    options_json      TEXT NOT NULL,          -- what the examiner chose and wrote for it
    content_json      TEXT NOT NULL,          -- the report itself, as assembled by the server
    content_sha256    TEXT NOT NULL,          -- of content_json exactly as stored
    created_at        TEXT NOT NULL,
    created_by_name   TEXT NOT NULL,
    created_by_id     TEXT NOT NULL
);

CREATE TRIGGER reports_no_update BEFORE UPDATE ON reports
BEGIN SELECT RAISE(ABORT, 'reports is append-only'); END;
CREATE TRIGGER reports_no_delete BEFORE DELETE ON reports
BEGIN SELECT RAISE(ABORT, 'reports is append-only'); END;
