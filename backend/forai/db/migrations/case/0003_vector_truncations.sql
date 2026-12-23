-- Passages whose embedding was computed from a shortened input, because the passage was
-- longer than the embedding model accepts. Such a vector stands for the beginning of the
-- passage only; search coverage statements count them.
--
-- Bookkeeping for a derived index, like chunk_vectors: rows are removed together with
-- the vectors they describe when an index is repaired.

CREATE TABLE vector_truncations (
    index_id          INTEGER NOT NULL REFERENCES vector_indexes(id),
    chunk_id          INTEGER NOT NULL REFERENCES chunks(id),
    PRIMARY KEY (index_id, chunk_id)
) WITHOUT ROWID;
