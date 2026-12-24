import { useCallback, useEffect, useRef, useState } from "react";

import { get } from "../api/client";
import type { AuditEntry, AuditVerification } from "../api/types";
import { CopyButton, Empty, ErrorNote, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatBytes, formatUtc, formatUtcSeconds, shortHash } from "../lib/format";

const PAGE = 200;

export function prettyPayload(raw: string | null | undefined): string {
  if (raw === null || raw === undefined) return "";
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

function EntryDetail({ caseUuid, entry }: { caseUuid: string; entry: AuditEntry }) {
  const [payload, setPayload] = useState<string | null>(entry.payload_json);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    setPayload(entry.payload_json);
    setError(null);
    if (entry.payload_json !== null) return;
    let cancelled = false;
    get<AuditEntry>(`/api/cases/${caseUuid}/audit/entries/${entry.seq}`)
      .then((full) => {
        if (!cancelled) setPayload(full.payload_json ?? "");
      })
      .catch((err) => {
        if (!cancelled) setError(err);
      });
    return () => {
      cancelled = true;
    };
  }, [caseUuid, entry]);

  return (
    <div>
      <div className="section">
        <div className="kv">
          <div className="k">Sequence</div>
          <div className="v mono">#{entry.seq}</div>
          <div className="k">Time (UTC)</div>
          <div className="v mono">{formatUtc(entry.ts)}</div>
          <div className="k">Actor</div>
          <div className="v">
            {entry.actor_name} <span className="mono faint">({entry.actor_id})</span>
          </div>
          <div className="k">Action</div>
          <div className="v mono">{entry.action}</div>
          <div className="k">Object</div>
          <div className="v mono">
            {entry.object_type} {entry.object_id}
          </div>
          <div className="k">Software version</div>
          <div className="v mono">{entry.software_version}</div>
          <div className="k">Previous entry hash</div>
          <div className="v mono">{entry.prev_hash}</div>
          <div className="k">Entry hash</div>
          <div className="v mono">
            {entry.entry_hash} <CopyButton text={entry.entry_hash} label="Copy entry hash" />
          </div>
        </div>
      </div>
      <div className="section">
        <h3>
          Payload
          {entry.payload_size !== undefined ? <span className="faint">({formatBytes(entry.payload_size)})</span> : null}
        </h3>
        <ErrorNote error={error} />
        {payload === null ? (
          <span className="muted">Loading full payload…</span>
        ) : (
          <pre className="json">{prettyPayload(payload)}</pre>
        )}
      </div>
    </div>
  );
}

export function AuditPage({ caseUuid }: { caseUuid: string }) {
  const base = `/api/cases/${caseUuid}`;
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [head, setHead] = useState<{ seq: number; hash: string } | null>(null);
  const [filter, setFilter] = useState("");
  const [applied, setApplied] = useState("");
  const [done, setDone] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [verification, setVerification] = useState<AuditVerification | null>(null);
  const [verifying, setVerifying] = useState(false);
  const token = useRef(0);
  const loadingRef = useRef(false);

  const load = useCallback(
    async (reset: boolean, action: string, before?: number) => {
      if (loadingRef.current && !reset) return;
      token.current += reset ? 1 : 0;
      const mine = token.current;
      loadingRef.current = true;
      setLoading(true);
      try {
        const query = new URLSearchParams({ newest_first: "true", limit: String(PAGE) });
        if (action) query.set("action", action);
        if (before !== undefined) query.set("before_seq", String(before));
        const data = await get<{ entries: AuditEntry[]; head: { seq: number; hash: string } }>(
          `${base}/audit?${query.toString()}`,
        );
        if (token.current !== mine) return;
        setHead(data.head);
        setEntries((current) => (reset ? data.entries : [...current, ...data.entries]));
        setDone(data.entries.length < PAGE);
        setError(null);
      } catch (err) {
        if (token.current === mine) setError(err);
      } finally {
        if (token.current === mine) {
          loadingRef.current = false;
          setLoading(false);
        }
      }
    },
    [base],
  );

  useEffect(() => {
    void load(true, applied);
  }, [load, applied]);

  const verify = async () => {
    setVerifying(true);
    try {
      setVerification(await get<AuditVerification>(`${base}/audit/verify`));
      setError(null);
    } catch (err) {
      setError(err);
    } finally {
      setVerifying(false);
    }
  };

  const columns: Column<AuditEntry>[] = [
    { key: "seq", header: "Seq", width: "70px", className: "mono", render: (e) => `#${e.seq}` },
    { key: "ts", header: "Time (UTC)", width: "170px", className: "mono", render: (e) => formatUtcSeconds(e.ts) },
    { key: "actor", header: "Actor", width: "minmax(100px, 0.6fr)", render: (e) => e.actor_name },
    { key: "action", header: "Action", width: "minmax(160px, 1fr)", className: "mono", render: (e) => e.action },
    {
      key: "object",
      header: "Object",
      width: "minmax(140px, 1fr)",
      className: "mono",
      render: (e) => `${e.object_type ?? ""} ${e.object_id ?? ""}`.trim(),
    },
    { key: "hash", header: "Entry hash", width: "124px", className: "mono", render: (e) => shortHash(e.entry_hash, 12) },
  ];

  const selectedEntry = entries.find((entry) => entry.seq === selected) ?? null;

  const listPane = (
    <>
      <div className="searchbar">
        <form
          className="row"
          style={{ flex: 1 }}
          onSubmit={(event) => {
            event.preventDefault();
            setApplied(filter.trim());
          }}
        >
          <label htmlFor="audit-filter" className="muted">
            Action starts with
          </label>
          <input
            id="audit-filter"
            type="search"
            className="mono"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="e.g. ai. or dataset."
            style={{ maxWidth: 240 }}
          />
          <button type="submit" className="btn">
            Filter
          </button>
          {applied ? (
            <button
              type="button"
              className="btn ghost"
              onClick={() => {
                setFilter("");
                setApplied("");
              }}
            >
              Clear
            </button>
          ) : null}
        </form>
        <button className="btn" onClick={() => void load(true, applied)} aria-label="Refresh audit log">
          <Icon name="refresh" /> Refresh
        </button>
        <button className="btn" disabled={verifying} onClick={() => void verify()}>
          <Icon name="audit" /> {verifying ? "Verifying…" : "Verify log and records"}
        </button>
        <a className="btn" href={`${base}/audit/export`} download>
          <Icon name="download" /> Export (JSONL)
        </a>
      </div>
      <div className="coverage">
        <ErrorNote error={error} />
        {head ? (
          <div className="row wrap">
            <span className="muted">Head</span>
            <span className="mono">
              #{head.seq} · {head.hash}
            </span>
            <CopyButton text={head.hash} label="Copy head hash" />
            <span className="faint">
              Record this hash in your notes; any later change to earlier entries changes it.
            </span>
          </div>
        ) : null}
        {verification ? (
          <Note kind={verification.ok ? "ok" : "error"}>
            <strong>{verification.ok ? "No problems found." : "Verification FAILED."}</strong>{" "}
            {verification.entries} log entries, {verification.ai_runs_checked} AI run records and{" "}
            {verification.artifacts_checked ?? 0} stored records in {verification.datasets_checked ?? 0} dataset(s)
            checked, head #
            {verification.head_seq} <span className="mono">{shortHash(verification.head_hash, 16)}</span>, verified at{" "}
            {formatUtc(verification.verified_at)}.
            {verification.problems.length > 0 ? (
              <pre className="json" style={{ marginTop: 6 }}>
                {JSON.stringify(verification.problems, null, 2)}
              </pre>
            ) : null}
            {verification.not_checked && verification.not_checked.length > 0 ? (
              <div style={{ marginTop: 4 }}>
                <strong>Not checked:</strong> {verification.not_checked.join("; ")}.
              </div>
            ) : null}
            {verification.resumed_imports && verification.resumed_imports.length > 0 ? (
              <div style={{ marginTop: 4 }}>
                <strong>Resumed imports:</strong> {verification.resumed_imports.join("; ")}
              </div>
            ) : null}
            <div style={{ marginTop: 4 }}>{verification.note}</div>
            {verification.covers ? (
              <details style={{ marginTop: 4 }}>
                <summary>What this check covers</summary>
                <div className="kv" style={{ marginTop: 4, maxHeight: "30vh", overflow: "auto" }}>
                  <div className="k">Covered</div>
                  <div className="v">
                    <ul style={{ margin: 0, paddingLeft: 18 }}>
                      {verification.covers.map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="k">Not covered</div>
                  <div className="v">
                    <ul style={{ margin: 0, paddingLeft: 18 }}>
                      {(verification.does_not_cover ?? []).map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </details>
            ) : null}
          </Note>
        ) : null}
      </div>
      <VirtualTable<AuditEntry>
        ariaLabel="Audit log entries, newest first"
        rows={entries}
        columns={columns}
        rowKey={(e) => e.seq}
        selectedKey={selected}
        onSelect={(e) => setSelected(e.seq)}
        onEndReached={() => {
          if (!done && entries.length > 0) void load(false, applied, entries[entries.length - 1].seq);
        }}
        keyboard
        minWidth={720}
        empty={<Empty title={loading ? "Loading…" : "No audit entries match."} />}
        footer={
          entries.length > 0 ? (
            <div className="faint" style={{ padding: "8px 10px" }}>
              {done ? "Start of log reached." : loading ? "Loading older entries…" : ""}
            </div>
          ) : null
        }
      />
    </>
  );

  const detailPane = (
    <>
      <div className="pane-head">
        <h2>Entry detail</h2>
      </div>
      <div className="pane-body">
        {selectedEntry ? (
          <EntryDetail caseUuid={caseUuid} entry={selectedEntry} />
        ) : (
          <Empty title="No entry selected">
            The audit log is append-only. Each entry includes the hash of the one before it.
          </Empty>
        )}
      </div>
    </>
  );

  return (
    <div className="page flush">
      <Panes
        storageKey="audit"
        panes={[
          { id: "list", label: "Audit entries", content: listPane },
          { id: "detail", label: "Entry detail", width: window.innerWidth < 1500 ? 380 : 480, min: 300, max: 900, content: detailPane },
        ]}
      />
    </div>
  );
}
