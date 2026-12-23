// Identity groups: the examiner's own statement that identifiers belong together. Nothing
// here is proposed by the software, and saving a group changes no record and no count.

import { useState } from "react";

import { post, put } from "../api/client";
import type { IdentityGroup, IdentityMember, IdentityView, Scope } from "../api/types";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { ErrorNote, Modal, Note } from "./common";

export const CATEGORIES = ["person", "organisation", "device", "account", "place", "other"];

export function memberKey(member: { kind: string; value: string }): string {
  return `${member.kind}\u0000${member.value}`;
}

function plain(members: IdentityMember[]): { kind: string; value: string }[] {
  return members.map((m) => ({ kind: m.kind, value: m.value }));
}

/** Create a group from chosen identifiers, or revise an existing one. */
export function GroupEditor({
  caseUuid,
  group,
  members,
  kindLabel,
  onClose,
  onSaved,
}: {
  caseUuid: string;
  group: IdentityGroup | null;
  members: IdentityMember[];
  kindLabel: (kind: string) => string;
  onClose: () => void;
  onSaved: (view: IdentityView) => void;
}) {
  const [name, setName] = useState(group?.name ?? "");
  const [category, setCategory] = useState(group?.category ?? "person");
  const [note, setNote] = useState(group?.note ?? "");
  const [kept, setKept] = useState<IdentityMember[]>(members);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const base = `/api/cases/${caseUuid}/identities`;
      const view = group
        ? await put<IdentityView>(`${base}/${group.item_uuid}`, {
            expected_version: group.version,
            name,
            category,
            note,
            members: plain(kept),
            reason,
          })
        : await post<IdentityView>(base, { name, category, note, members: plain(kept) });
      onSaved(view);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={group ? `Revise identity group (version ${group.version})` : "New identity group"}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn primary" disabled={busy || !name.trim() || kept.length === 0} onClick={() => void save()}>
            {group ? "Save as new version" : "Create group"}
          </button>
        </>
      }
    >
      <div className="stack">
        <Note kind="info">
          A group records your own conclusion that these identifiers belong together. The workbench does not check or
          suggest it. It changes no record and no count, and every version is kept.
        </Note>
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="ig-name">Name of the group</label>
          <input id="ig-name" type="text" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="ig-category">What it stands for</label>
          <select id="ig-category" value={category} onChange={(e) => setCategory(e.target.value)}>
            {CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="ig-note">Why these belong together (your reasoning, with the records it rests on)</label>
          <textarea id="ig-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        <div>
          <h3>Identifiers in the group ({kept.length})</h3>
          <ul className="ent-members">
            {kept.map((member) => (
              <li key={memberKey(member)}>
                <span className="faint">{kindLabel(member.kind)}</span>
                <span className="mono ent-value">{member.value}</span>
                <button
                  className="btn small ghost"
                  onClick={() => setKept(kept.filter((m) => memberKey(m) !== memberKey(member)))}
                  aria-label={`Take ${member.value} out of the group`}
                >
                  Take out
                </button>
              </li>
            ))}
          </ul>
        </div>
        {group ? (
          <div className="field">
            <label htmlFor="ig-reason">Reason for this change (kept with the version)</label>
            <input id="ig-reason" type="text" value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

/** One group: its members with their record counts in scope, and every earlier version. */
export function GroupDetail({
  caseUuid,
  itemUuid,
  scope,
  readOnly,
  kindLabel,
  onOpenEntity,
  onChanged,
}: {
  caseUuid: string;
  itemUuid: string;
  scope: Scope;
  readOnly: boolean;
  kindLabel: (kind: string) => string;
  onOpenEntity: (id: number) => void;
  onChanged: () => void;
}) {
  const base = `/api/cases/${caseUuid}/identities/${itemUuid}`;
  const scopeKey = JSON.stringify(scope);
  const view = useLoad(() => post<IdentityView>(`${base}/view`, { scope }), [base, scopeKey]);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);

  if (view.error) return <ErrorNote error={view.error} />;
  if (!view.data) return <div className="pane-body muted">Loading…</div>;
  const { item, history } = view.data;

  const remove = async () => {
    setError(null);
    try {
      await put<IdentityView>(base, { expected_version: item.version, status: "removed", reason });
      setRemoving(false);
      setReason("");
      void view.reload();
      onChanged();
    } catch (err) {
      setError(err);
    }
  };

  return (
    <>
      <div className="pane-head">
        <h2>Identity group</h2>
        <span className="spacer" />
        {item.status === "active" && !readOnly ? (
          <>
            <button className="btn small" onClick={() => setEditing(true)}>
              Revise
            </button>
            <button className="btn small" onClick={() => setRemoving(true)}>
              Remove
            </button>
          </>
        ) : null}
      </div>
      <div className="pane-body stack ent-detail">
        <div>
          <div className="row">
            <strong className="ent-title">{item.name}</strong>
            <span className="badge confirmed">Examiner's grouping</span>
            {item.status === "removed" ? <span className="badge danger">Removed</span> : null}
          </div>
          <div className="muted">
            {item.category} · version {item.version} by {item.created_by_name}, {formatUtcSeconds(item.created_at)} UTC
          </div>
        </div>
        {item.note ? <div className="ent-note">{item.note}</div> : null}
        {item.status === "removed" ? <Note kind="warn">Removed: {item.reason}</Note> : null}
        <Note kind="info">
          {formatCount(item.records_any_member ?? 0)} record(s) in scope mention at least one of these identifiers, as
          far as identifiers have been looked for. The group is your statement; the records do not say that these
          identifiers belong to one {item.category}.
        </Note>
        <ErrorNote error={error} />
        <table className="ent-table">
          <thead>
            <tr>
              <th>Kind</th>
              <th>Identifier</th>
              <th className="num">Records</th>
            </tr>
          </thead>
          <tbody>
            {item.members.map((member) => (
              <tr key={memberKey(member)}>
                <td className="faint">{kindLabel(member.kind)}</td>
                <td className="mono ent-value">
                  {member.entity_id ? (
                    <button className="linklike" onClick={() => onOpenEntity(member.entity_id as number)}>
                      {member.value}
                    </button>
                  ) : (
                    <span title="Not in the list of identifiers found in records">{member.value}</span>
                  )}
                </td>
                <td className="num">{member.entity_id ? formatCount(member.records ?? 0) : "not found"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div>
          <h3>Versions</h3>
          <ul className="ent-history">
            {history.map((version) => (
              <li key={version.version}>
                <span className="mono">v{version.version}</span> {formatUtcSeconds(version.created_at)} UTC ·{" "}
                {version.created_by_name} · {version.status === "removed" ? "removed" : `${version.members.length} identifier(s)`}
                {version.reason ? <span className="muted"> — {version.reason}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      </div>
      {editing ? (
        <GroupEditor
          caseUuid={caseUuid}
          group={item}
          members={item.members}
          kindLabel={kindLabel}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            void view.reload();
            onChanged();
          }}
        />
      ) : null}
      {removing ? (
        <Modal
          title="Remove identity group"
          onClose={() => setRemoving(false)}
          footer={
            <>
              <button className="btn" onClick={() => setRemoving(false)}>
                Cancel
              </button>
              <button className="btn primary" disabled={!reason.trim()} onClick={() => void remove()}>
                Remove group
              </button>
            </>
          }
        >
          <div className="stack">
            <span>The group stays in the case with all its versions and is marked as removed.</span>
            <div className="field">
              <label htmlFor="ig-remove-reason">Reason</label>
              <input id="ig-remove-reason" type="text" value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
            </div>
          </div>
        </Modal>
      ) : null}
    </>
  );
}
