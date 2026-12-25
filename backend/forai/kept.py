"""Results over all records of a case that are kept between requests.

A few answers that many pages ask for rest on every record of a case - how many there are
of each type, which header lines read like an instruction - and take a second or more where
there are a million. Records are only ever added and never changed, so such an answer stays
right until a record is added or one of the small tables it also rests on changes.

The rule for everything kept here:

* it is of one case, and held under what it rests on: which database this is, the datasets
  and evidence items as they are now, and the number of the newest record. That is read in
  the read transaction of the request that uses the answer (``db.reading``), so an answer
  of an earlier state is never given and nobody has to remember to clear anything;
* records added since are read and joined to what is there; any other change begins anew;
* it is bounded: a few cases, and nothing larger than ``MOST_ITEMS``. What is larger is
  worked out for each request, which is slower and gives the same;
* it is in memory only and is never written to the case.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

MOST_ENTRIES = 16            # answers of all cases together; the one used longest ago goes
MOST_ITEMS = 1_000_000       # of one answer

# From the records after one number up to another, both of this state of the case.
Read = Callable[[int, int], Any]
Join = Callable[[Any, Any], Any]


class _Entry:
    def __init__(self) -> None:
        self.lock = threading.Lock()      # held while the answer is worked out: others wait for it
        self.rests_on: Any = None
        self.newest = -1
        self.value: Any = None


_entries: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
_lock = threading.Lock()


def forget_all() -> None:
    """For measuring what a first request after a start costs. Nothing has to call it for an
    answer to be right."""
    with _lock:
        _entries.clear()


def _rests_on(conn: sqlite3.Connection) -> tuple[str, Any]:
    """The case, and everything but its records that a kept answer can rest on. A case that
    was deleted and imported again has the same identifier; the entry the import wrote into
    its log tells the two apart, and so does the first entry of another case."""
    case = conn.execute("SELECT case_uuid FROM case_info WHERE id = 1").fetchone()
    log = [conn.execute(f"SELECT entry_hash FROM audit_log {which} LIMIT 1").fetchone() for which in (
        "ORDER BY seq", "WHERE action = 'case.imported' ORDER BY seq DESC")]
    datasets = conn.execute("SELECT id, name, evidence_item_id, source_file_id, withdrawn, created_at"
                            " FROM datasets ORDER BY id").fetchall()
    items = conn.execute("SELECT id, evidence_number FROM evidence_items ORDER BY id").fetchall()
    return str(case[0]) if case else "", (
        tuple(row[0] if row else None for row in log), tuple(map(tuple, datasets)), tuple(map(tuple, items)))


def over_records(conn: sqlite3.Connection, name: str, read: Read, join: Join) -> Any:
    """The answer called ``name`` for the state of the case that ``conn`` sees: ``read`` gives
    it for a range of record numbers, ``join`` puts two of them together. The caller holds a
    read transaction and does not change what it is given."""
    assert conn.in_transaction, "what a kept answer rests on is read together with its use"
    case, rests_on = _rests_on(conn)
    newest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    if not case:
        return read(0, newest)
    with _lock:
        entry = _entries.setdefault((case, name), _Entry())
        _entries.move_to_end((case, name))
        while len(_entries) > MOST_ENTRIES:
            _entries.popitem(last=False)
    with entry.lock:
        same = entry.rests_on == rests_on
        if same and entry.newest == newest:
            return entry.value
        if same and entry.newest < newest:
            value = join(entry.value, read(entry.newest, newest))
        else:
            value = read(0, newest)
            if same:                       # this request sees the case as it was a moment ago
                return value
        if len(value) <= MOST_ITEMS:
            entry.rests_on, entry.newest, entry.value = rests_on, newest, value
        return value
