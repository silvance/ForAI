-- Two small indexes, each of a few records only:
--   * the copies of earlier records, for "exclude duplicates" (forai/search/filters.py);
--   * the records whose text reads like an instruction to an AI system, which the triage
--     queue lists first and a filter asks for.
-- Without them every such request reads all the records of the case to find the few.

CREATE INDEX idx_artifacts_duplicates ON artifacts(record_sha256) WHERE duplicate_of IS NOT NULL;
CREATE INDEX idx_artifacts_flagged ON artifacts(id) WHERE injection_flags IS NOT NULL;
