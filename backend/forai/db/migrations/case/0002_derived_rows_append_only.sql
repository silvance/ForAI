-- Normalised timestamps and passage boundaries are written once, with the record they
-- belong to, and never changed afterwards. (The records themselves are already protected
-- by artifacts_no_update / artifacts_no_delete.)

CREATE TRIGGER artifact_timestamps_no_update BEFORE UPDATE ON artifact_timestamps
BEGIN SELECT RAISE(ABORT, 'artifact_timestamps is append-only'); END;
CREATE TRIGGER artifact_timestamps_no_delete BEFORE DELETE ON artifact_timestamps
BEGIN SELECT RAISE(ABORT, 'artifact_timestamps is append-only'); END;

CREATE TRIGGER chunks_no_update BEFORE UPDATE ON chunks
BEGIN SELECT RAISE(ABORT, 'chunks is append-only'); END;
CREATE TRIGGER chunks_no_delete BEFORE DELETE ON chunks
BEGIN SELECT RAISE(ABORT, 'chunks is append-only'); END;
