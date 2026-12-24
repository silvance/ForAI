import { useEffect, useRef, useState, type ReactNode } from "react";

import { Modal, ProgressBar } from "./components/common";
import { Icon } from "./components/Icon";
import { ROW_MOVE_EVENT } from "./components/VirtualTable";
import { formatBytes, formatCount, shortHash } from "./lib/format";
import { buildHash, navigate, parseHash, useRoute } from "./lib/router";
import { SHORTCUT_HELP, interpretKey, isTypingTarget, requestSearchFocus } from "./lib/shortcuts";
import { AnalysisPage } from "./pages/AnalysisPage";
import { AuditPage } from "./pages/AuditPage";
import { CasesPage } from "./pages/CasesPage";
import { DashboardPage } from "./pages/DashboardPage";
import { CommunicationsPage } from "./pages/CommunicationsPage";
import { EntitiesPage } from "./pages/EntitiesPage";
import { EvidencePage } from "./pages/EvidencePage";
import { NotesPage } from "./pages/NotesPage";
import { ReportsPage } from "./pages/ReportsPage";
import { TimelinePage } from "./pages/TimelinePage";
import { TranslationPage } from "./pages/TranslationPage";
import { DocumentsPage } from "./pages/DocumentsPage";
import { PicturesPage } from "./pages/PicturesPage";
import { TriagePage } from "./pages/TriagePage";
import { SearchPage } from "./pages/SearchPage";
import { SettingsPage } from "./pages/SettingsPage";
import { useApp } from "./state/app";
import { useSession } from "./state/session";

const NAV = [
  { path: "/", label: "Dashboard", icon: "dashboard", key: "g d" },
  { path: "/cases", label: "Cases", icon: "cases", key: "g c" },
  { path: "/evidence", label: "Evidence", icon: "evidence", key: "g e" },
  { path: "/search", label: "Search", icon: "search", key: "g s" },
  { path: "/timeline", label: "Timeline", icon: "clock", key: "g i" },
  { path: "/entities", label: "Entities", icon: "user", key: "g y" },
  { path: "/communications", label: "Communications", icon: "comms", key: "g m" },
  { path: "/triage", label: "Triage", icon: "triage", key: "g r" },
  { path: "/translation", label: "Translation", icon: "translate", key: "g x" },
  { path: "/pictures", label: "Pictures", icon: "picture", key: "g u" },
  { path: "/documents", label: "Documents", icon: "pages", key: "g o" },
  { path: "/analysis", label: "AI Analysis", icon: "analysis", key: "g a" },
  { path: "/notes", label: "Notes", icon: "note", key: "g n" },
  { path: "/reports", label: "Reports", icon: "doc", key: "g p" },
  { path: "/audit", label: "Audit Log", icon: "audit", key: "g l" },
  { path: "/settings", label: "Settings", icon: "settings", key: "g t" },
];

const CASE_BOUND = new Set(["/evidence", "/search", "/timeline", "/entities", "/communications", "/triage", "/translation", "/pictures", "/documents", "/analysis", "/notes", "/reports", "/audit"]);

function NoCase() {
  return (
    <div className="page">
      <div className="empty">
        <strong>No case is open</strong>
        <div>Open or create a case to work with evidence, search, AI analysis, notes and the audit log.</div>
        <a className="btn primary" href={buildHash("/cases")}>
          Go to Cases
        </a>
      </div>
    </div>
  );
}

function StatusBar() {
  const { status, statusError, indexStatus, caseUuid } = useApp();
  if (!status) {
    return (
      <footer className="statusbar" aria-label="Status bar">
        <div className="cell grow">
          <span className={`dot ${statusError ? "bad" : ""}`} />
          {statusError ?? "Connecting to the workbench server…"}
        </div>
      </footer>
    );
  }
  const inference = status.inference;
  const jobs = status.jobs;
  const firstJob = jobs[0];
  const disk = status.resources.disk;
  const memory = status.resources.memory;
  const indexed = indexStatus ? `${formatCount(indexStatus.embedded_chunks)} / ${formatCount(indexStatus.total_chunks)}` : null;
  return (
    <footer className="statusbar" aria-label="Status bar">
      <div
        className="cell shrink"
        title={
          statusError
            ? `Workbench server: ${statusError}`
            : inference.ok
              ? `Inference server reachable (${inference.network})`
              : `Inference server not reachable: ${inference.detail}`
        }
      >
        <span className={`dot ${statusError ? "bad" : inference.ok ? "ok" : "bad"}`} />
        {statusError ? (
          <span>Workbench server unreachable</span>
        ) : (
          <span>
            Inference: {inference.ok ? "connected" : "offline"} · {inference.provider} ·{" "}
            <span className="mono">{inference.base_url}</span>
            {inference.version ? ` · v${inference.version}` : ""}
          </span>
        )}
      </div>
      <div className="cell" title="Chat model used for AI answers">
        Chat: <span className="mono">{inference.chat_model || "not selected"}</span>
      </div>
      <div className="cell" title="Embedding model used for semantic search">
        Embed: <span className="mono">{inference.embedding_model || "not selected"}</span>
      </div>
      {caseUuid && indexed ? (
        <div className="cell" title={indexStatus?.detail || "Passages embedded for semantic search in the open case"}>
          Index: {indexed} passages
        </div>
      ) : null}
      <div className="cell grow">
        {firstJob ? (
          <>
            <span className="dot busy" />
            <span className="truncate">
              {jobs.length > 1 ? `${jobs.length} jobs · ` : ""}
              {firstJob.kind} #{firstJob.job_id}: {firstJob.message || "running"}
            </span>
            <span style={{ width: 90 }}>
              <ProgressBar current={firstJob.current} total={firstJob.total} label="Job progress" />
            </span>
            {firstJob.total > 0 ? (
              <span>
                {formatCount(firstJob.current)} / {formatCount(firstJob.total)}
              </span>
            ) : null}
          </>
        ) : (
          <span className="faint">No jobs running</span>
        )}
      </div>
      {disk ? <div className="cell">Disk free: {formatBytes(disk.free)}</div> : null}
      {memory ? <div className="cell">Memory free: {formatBytes(memory.available)}</div> : null}
      <div className="cell" style={{ borderRight: 0 }}>
        v{status.version}
      </div>
    </footer>
  );
}

function HelpOverlay({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose}>
      <table className="plain">
        <tbody>
          {SHORTCUT_HELP.map((item) => (
            <tr key={item.keys.join("+")}>
              <td style={{ width: 110 }}>
                {item.keys.map((key, index) => (
                  <span key={key}>
                    {index > 0 ? <span className="faint"> then </span> : null}
                    <kbd>{key}</kbd>
                  </span>
                ))}
              </td>
              <td>{item.text}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted" style={{ marginTop: 10 }}>
        Shortcuts are ignored while you are typing in a field. Splitters between panes can be moved with the
        arrow keys when focused.
      </p>
    </Modal>
  );
}

export function App() {
  const route = useRoute();
  const app = useApp();
  const session = useSession();
  const [help, setHelp] = useState(false);
  const pendingG = useRef<number | null>(null);
  const routeRef = useRef(route.path);
  routeRef.current = route.path;

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "Escape") {
        if (isTypingTarget(event.target)) (event.target as HTMLElement).blur();
        setHelp(false);
        return;
      }
      if (isTypingTarget(event.target)) return;
      if (document.querySelector(".overlay")) return;
      const wasPending = pendingG.current !== null;
      if (wasPending) {
        window.clearTimeout(pendingG.current as number);
        pendingG.current = null;
      }
      const action = interpretKey(event.key, wasPending);
      if (!action) return;
      switch (action.type) {
        case "pending-g":
          pendingG.current = window.setTimeout(() => {
            pendingG.current = null;
          }, 1200);
          break;
        case "navigate":
          event.preventDefault();
          navigate(action.path);
          break;
        case "focus-search":
          event.preventDefault();
          if (routeRef.current !== "/search") navigate("/search");
          requestSearchFocus();
          break;
        case "help":
          event.preventDefault();
          setHelp(true);
          break;
        case "row":
          event.preventDefault();
          window.dispatchEvent(new CustomEvent(ROW_MOVE_EVENT, { detail: { delta: action.delta } }));
          break;
        default:
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Record ids in the address belong to one case; drop them when another case is opened.
  const previousCase = useRef(app.caseUuid);
  useEffect(() => {
    if (previousCase.current !== app.caseUuid) {
      if (previousCase.current !== null && Object.keys(parseHash(window.location.hash).params).length > 0) {
        navigate(routeRef.current);
      }
      previousCase.current = app.caseUuid;
    }
  }, [app.caseUuid]);

  const needsCase = CASE_BOUND.has(route.path);
  let page: ReactNode;
  if (needsCase && !app.caseUuid) page = <NoCase />;
  else if (needsCase && !app.currentCase)
    page = (
      <div className="page">
        <div className="empty">{app.caseError ?? "Opening case…"}</div>
      </div>
    );
  else {
    const uuid = app.caseUuid as string;
    switch (route.path) {
      case "/":
        page = <DashboardPage />;
        break;
      case "/cases":
        page = <CasesPage />;
        break;
      case "/evidence":
        page = <EvidencePage key={uuid} caseUuid={uuid} />;
        break;
      case "/search":
        page = <SearchPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/analysis":
        page = <AnalysisPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/timeline":
        page = <TimelinePage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/entities":
        page = <EntitiesPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/communications":
        page = <CommunicationsPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/triage":
        page = <TriagePage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/translation":
        page = <TranslationPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/pictures":
        page = <PicturesPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/documents":
        page = <DocumentsPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/notes":
        page = <NotesPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/reports":
        page = <ReportsPage key={uuid} caseUuid={uuid} params={route.params} />;
        break;
      case "/audit":
        page = <AuditPage key={uuid} caseUuid={uuid} />;
        break;
      case "/settings":
        page = <SettingsPage />;
        break;
      default:
        page = (
          <div className="page">
            <div className="empty">
              <strong>Page not found</strong>
              <a href={buildHash("/")}>Back to the dashboard</a>
            </div>
          </div>
        );
    }
  }

  const current = app.currentCase;
  return (
    <div className="app">
      <nav className="nav" aria-label="Main navigation">
        <div className="brand">
          <svg className="mark" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
            <path d="M2 2.5h12v11H2zM5 5.5h6M5 8h6M5 10.5h3" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          ForAI Workbench
        </div>
        <ul>
          {NAV.map((item) => (
            <li key={item.path}>
              <a
                className="item"
                href={buildHash(item.path)}
                aria-current={route.path === item.path ? "page" : undefined}
              >
                <Icon name={item.icon} />
                {item.label}
                <span className="key" aria-hidden="true">
                  {item.key}
                </span>
              </a>
            </li>
          ))}
        </ul>
        <div className="nav-foot">
          <button className="linklike" onClick={() => setHelp(true)}>
            Keyboard shortcuts (?)
          </button>
          <div style={{ marginTop: 4 }}>Offline · local data only</div>
        </div>
      </nav>

      <header className="topbar">
        <label htmlFor="case-select" className="muted">
          Case
        </label>
        <select
          id="case-select"
          className="case-select"
          value={app.caseUuid ?? ""}
          onChange={(e) => app.openCase(e.target.value || null)}
        >
          <option value="">— no case open —</option>
          {app.cases.map((item) => (
            <option key={item.case_uuid} value={item.case_uuid}>
              {item.case_number} — {item.name}
              {item.status === "archived" ? " (archived)" : ""}
            </option>
          ))}
        </select>
        {current ? (
          <>
            {current.status === "archived" ? (
              <span className="badge warn" title="Archived cases cannot be changed until they are reopened.">
                <Icon name="lock" /> Archived — read-only
              </span>
            ) : null}
            <span className="case-meta truncate">
              {formatCount(current.counts.artifacts)} records · {formatCount(current.counts.datasets)} datasets ·
              audit head <span className="mono">#{current.audit_head.seq} {shortHash(current.audit_head.hash, 10)}</span>
            </span>
          </>
        ) : null}
        <span className="spacer" />
        <span
          className="muted truncate"
          title={
            session.accounts
              ? "Signed in. What you do is recorded in the audit log under this examiner."
              : "Examiner recorded in the audit log"
          }
        >
          <Icon name="user" />{" "}
          {app.status?.examiner_set ? `${app.status.examiner.name} (${app.status.examiner.examiner_id})` : "No examiner profile"}
        </span>
        {session.accounts ? (
          <button
            className="btn ghost small"
            onClick={() => void session.signOut()}
            title={`Sign out ${session.account?.username ?? ""}`}
          >
            Sign out
          </button>
        ) : null}
        <button className="btn ghost small" onClick={() => setHelp(true)} aria-label="Keyboard shortcuts">
          <Icon name="help" />
        </button>
      </header>

      <main className="main">
        {app.status && !app.status.examiner_set ? (
          <div className="banner" role="status">
            <Icon name="warn" />
            No examiner profile is set. Actions that change a case are blocked until you add one, so every audit
            entry names who acted.
            <a href={buildHash("/settings")}>Open Settings</a>
          </div>
        ) : null}
        {needsCase && current?.status === "archived" ? (
          <div className="banner readonly" role="status">
            <Icon name="lock" /> ARCHIVED — read-only. Reopen the case on the Cases page to make changes.
          </div>
        ) : null}
        {page}
      </main>

      <StatusBar />

      <div className="toasts" aria-live="polite">
        {app.toasts.map((toast) => (
          <div key={toast.id} className={`toast ${toast.kind}`} role={toast.kind === "error" ? "alert" : "status"}>
            {toast.text}
          </div>
        ))}
      </div>
      {help ? <HelpOverlay onClose={() => setHelp(false)} /> : null}
    </div>
  );
}
