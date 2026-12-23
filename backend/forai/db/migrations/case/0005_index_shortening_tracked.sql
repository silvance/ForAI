-- Whether every vector of an index was made while the endpoint was asked to refuse input
-- that is too long for the embedding model. Only then is vector_truncations the complete
-- list of passages embedded from their beginning only. An index that existed before this
-- column did keeps 0: for it, that is not known.

ALTER TABLE vector_indexes ADD COLUMN shortening_tracked INTEGER NOT NULL DEFAULT 0
    CHECK (shortening_tracked IN (0, 1));
