import { ProgressBar, StatusBadge } from "../components/common";
import { Icon } from "../components/Icon";
import { formatBytes, formatCount, formatUtcSeconds, shortHash } from "../lib/format";
import { buildHash, navigate } from "../lib/router";
import { useApp } from "../state/app";

export function DashboardPage() {
  const app = useApp();
  const current = app.currentCase;
  const status = app.status;
  const index = app.indexStatus;
  const caseJobs = (status?.jobs ?? []).filter((job) => !app.caseUuid || job.case_uuid === app.caseUuid);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Dashboard</h1>
      </div>
      <div className="stack">
        {current ? (
          <section className="panel">
            <header>
              <h2>Open case</h2>
              <StatusBadge status={current.status} />
              <span className="spacer" />
              <a className="btn small" href={buildHash("/evidence")}>
                <Icon name="upload" /> Import evidence
              </a>
              <a className="btn small" href={buildHash("/search")}>
                <Icon name="search" /> Search
              </a>
              <a className="btn small" href={buildHash("/analysis")}>
                <Icon name="analysis" /> Ask the AI
              </a>
            </header>
            <div className="body stack">
              <div>
                <span className="mono">{current.case_number}</span> · <strong>{current.name}</strong>
                {current.description ? <p className="muted" style={{ marginTop: 4 }}>{current.description}</p> : null}
              </div>
              <div className="cards">
                <div className="panel stat">
                  <div className="value">{formatCount(current.counts.evidence_items)}</div>
                  <div className="label">Evidence items</div>
                </div>
                <div className="panel stat">
                  <div className="value">{formatCount(current.counts.datasets)}</div>
                  <div className="label">Datasets</div>
                </div>
                <div className="panel stat">
                  <div className="value">{formatCount(current.counts.artifacts)}</div>
                  <div className="label">Source records</div>
                </div>
                <div className="panel stat">
                  <div className="value">{formatCount(current.counts.ai_runs)}</div>
                  <div className="label">AI runs, reviewed or not</div>
                </div>
              </div>
              <div className="kv">
                <div className="k">Created</div>
                <div className="v">
                  {formatUtcSeconds(current.created_at)} by {current.examiner_name} ({current.examiner_id})
                  {current.organization ? `, ${current.organization}` : ""}
                </div>
                <div className="k">Audit log head</div>
                <div className="v mono">
                  #{current.audit_head.seq} · {shortHash(current.audit_head.hash, 24)}{" "}
                  <a href={buildHash("/audit")}>open audit log</a>
                </div>
                <div className="k">Semantic index</div>
                <div className="v">
                  {index ? (
                    <>
                      {formatCount(index.embedded_chunks)} of {formatCount(index.total_chunks)} passages embedded
                      {index.detail ? <span className="muted"> — {index.detail}</span> : null}
                    </>
                  ) : (
                    <span className="muted">not available</span>
                  )}
                </div>
              </div>
            </div>
          </section>
        ) : (
          <section className="panel">
            <header>
              <h2>Cases</h2>
              <span className="spacer" />
              <a className="btn small primary" href={buildHash("/cases")}>
                <Icon name="plus" /> New or import case
              </a>
            </header>
            <div className="body">
              {app.cases.length === 0 ? (
                <p className="muted">No cases yet. Create one on the Cases page to begin.</p>
              ) : (
                <table className="plain">
                  <thead>
                    <tr>
                      <th>Case number</th>
                      <th>Name</th>
                      <th>Status</th>
                      <th>Updated</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {app.cases.slice(0, 12).map((item) => (
                      <tr key={item.case_uuid}>
                        <td className="mono">{item.case_number}</td>
                        <td>{item.name}</td>
                        <td>
                          <StatusBadge status={item.status} />
                        </td>
                        <td className="mono">{formatUtcSeconds(item.updated_at)}</td>
                        <td>
                          <button
                            className="btn small"
                            onClick={() => {
                              app.openCase(item.case_uuid);
                              navigate("/");
                            }}
                          >
                            Open
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </section>
        )}

        <div className="grid-2">
          <section className="panel">
            <header>
              <h2>Inference server</h2>
              <span className="spacer" />
              <a className="btn small" href={buildHash("/settings")}>
                Settings
              </a>
            </header>
            <div className="body">
              {status ? (
                <div className="kv">
                  <div className="k">Connection</div>
                  <div className="v">
                    <span className={`badge ${status.inference.ok ? "ok" : "danger"}`}>
                      {status.inference.ok ? "connected" : "offline"}
                    </span>{" "}
                    {status.inference.ok ? null : <span className="muted">{status.inference.detail}</span>}
                    {status.policy.start_ollama && status.inference.started_here?.sentence ? (
                      <div className="muted">{status.inference.started_here.sentence}</div>
                    ) : null}
                  </div>
                  <div className="k">Endpoint</div>
                  <div className="v mono">
                    {status.inference.provider} · {status.inference.base_url} ({status.inference.network})
                  </div>
                  <div className="k">Chat model</div>
                  <div className="v mono">{status.inference.chat_model || "not selected"}</div>
                  <div className="k">Embedding model</div>
                  <div className="v mono">{status.inference.embedding_model || "not selected"}</div>
                  <div className="k">Loaded now</div>
                  <div className="v mono">
                    {status.inference.running.length
                      ? status.inference.running.map((m) => `${m.name} (${formatBytes(m.size_vram ?? m.size)})`).join(", ")
                      : "none"}
                  </div>
                </div>
              ) : (
                <p className="muted">{app.statusError ?? "Loading…"}</p>
              )}
            </div>
          </section>

          <section className="panel">
            <header>
              <h2>Workstation</h2>
            </header>
            <div className="body">
              {status ? (
                <div className="kv">
                  <div className="k">Data directory</div>
                  <div className="v mono">{status.data_dir}</div>
                  <div className="k">Disk free</div>
                  <div className="v">
                    {status.resources.disk
                      ? `${formatBytes(status.resources.disk.free)} of ${formatBytes(status.resources.disk.total)}`
                      : "unknown"}
                  </div>
                  <div className="k">Memory available</div>
                  <div className="v">
                    {status.resources.memory
                      ? `${formatBytes(status.resources.memory.available)} of ${formatBytes(status.resources.memory.total)}`
                      : "unknown"}
                  </div>
                  <div className="k">Listening on</div>
                  <div className="v mono">{status.policy.bind_host}</div>
                </div>
              ) : null}
            </div>
          </section>
        </div>

        <section className="panel">
          <header>
            <h2>Running jobs</h2>
          </header>
          <div className="body">
            {caseJobs.length === 0 ? (
              <span className="muted">No jobs are running.</span>
            ) : (
              <table className="plain">
                <tbody>
                  {caseJobs.map((job) => (
                    <tr key={`${job.case_uuid}-${job.job_id}`}>
                      <td className="mono">
                        {job.kind} #{job.job_id}
                      </td>
                      <td>{job.message}</td>
                      <td style={{ width: 200 }}>
                        <ProgressBar current={job.current} total={job.total} />
                      </td>
                      <td className="num">
                        {formatCount(job.current)}
                        {job.total > 0 ? ` / ${formatCount(job.total)}` : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
