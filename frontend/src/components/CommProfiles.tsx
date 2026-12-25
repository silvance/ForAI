// Conversation profiles: the examiner says, per dataset, which field holds the sender,
// the recipients, a thread identifier, the message text and an attachment. The workbench
// suggests from field names only and applies nothing by itself.

import { useEffect, useState } from "react";

import { get, put } from "../api/client";
import type { CommDatasetFields, CommDatasetStatus, CommProfile, CommStatus } from "../api/types";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { useApp } from "../state/app";
import { ErrorNote, Modal, Note } from "./common";

const BUILT_LABEL: Record<CommDatasetStatus["built"], string> = {
  no_profile: "No profile",
  to_clear: "Profile removed — conversations still to be cleared",
  current: "Conversations built",
  stale: "Profile changed — conversations to be rebuilt",
  not_built: "Conversations not built yet",
  incomplete: "Building was interrupted",
};

const SEPARATORS: { value: string; label: string }[] = [
  { value: "", label: "none — the whole value is one recipient" },
  { value: ";", label: "semicolon ( ; )" },
  { value: ",", label: "comma ( , )" },
  { value: "|", label: "vertical bar ( | )" },
  { value: "\n", label: "line break" },
];

const FIELD_ROWS: { key: keyof Draft; label: string; hint: string }[] = [
  { key: "sender_field", label: "Sender", hint: "who sent the message or made the call" },
  { key: "recipients_field", label: "Recipients", hint: "who it was sent to" },
  { key: "thread_field", label: "Thread identifier", hint: "a value the source gives to all messages of one conversation" },
  { key: "body_field", label: "Message text", hint: "shown as the message; without it the whole record is shown" },
  { key: "attachment_field", label: "Attachment", hint: "a file name or note about an attachment" },
];

interface Draft {
  sender_field: string;
  recipients_field: string;
  recipients_separator: string;
  thread_field: string;
  body_field: string;
  attachment_field: string;
}

function describe(profile: CommProfile): string {
  const parts = [
    profile.sender_field && `sender: ${profile.sender_field}`,
    profile.recipients_field && `recipients: ${profile.recipients_field}`,
    profile.thread_field && `thread: ${profile.thread_field}`,
    profile.body_field && `text: ${profile.body_field}`,
    profile.attachment_field && `attachment: ${profile.attachment_field}`,
  ].filter(Boolean);
  return parts.join(" · ");
}

function ProfileForm({
  caseUuid,
  datasetId,
  onSaved,
  onCancel,
}: {
  caseUuid: string;
  datasetId: number;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { readOnly, notify } = useApp();
  const base = `/api/cases/${caseUuid}/comms/datasets/${datasetId}`;
  const info = useLoad(() => get<CommDatasetFields>(base), [base]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const data = info.data;
  const active = data?.profile && data.profile.status === "active" ? data.profile : null;
  useEffect(() => {
    if (!data) return;
    const from = active ?? data.suggestion;
    setDraft({
      sender_field: from.sender_field ?? "",
      recipients_field: from.recipients_field ?? "",
      recipients_separator: from.recipients_separator ?? "",
      thread_field: from.thread_field ?? "",
      body_field: from.body_field ?? "",
      attachment_field: from.attachment_field ?? "",
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const save = async (body: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      const saved = await put<{ fields_not_seen: string[] }>(`${base}/profile`, {
        expected_version: data?.profile?.version ?? 0,
        ...body,
      });
      if (saved.fields_not_seen.length) {
        notify(
          `Saved. Not seen in the first ${data?.sampled ?? 0} record(s): ${saved.fields_not_seen.join(", ")}. Check the spelling.`,
          "info",
        );
      }
      onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (!data || !draft) {
    return info.error ? <ErrorNote error={info.error} /> : <span className="muted">Loading…</span>;
  }
  const grouping = draft.sender_field || draft.recipients_field || draft.thread_field;
  return (
    <div className="stack">
      <h3 className="com-form-title">{data.name}</h3>
      {active ? null : (
        <Note kind="warn">
          The selections below are a suggestion: sender and recipients are the fields mapped as actor and recipients at
          the import, where there are any; the others come from the field names alone. Check each against the example
          values before saving.
        </Note>
      )}
      <table className="ent-table com-profile-form">
        <tbody>
          {FIELD_ROWS.map((row) => {
            const example = data.fields.find((f) => f.name === draft[row.key])?.example;
            return (
              <tr key={row.key}>
                <th scope="row">
                  <label htmlFor={`com-${row.key}`}>{row.label}</label>
                  <div className="faint">{row.hint}</div>
                </th>
                <td>
                  <select
                    id={`com-${row.key}`}
                    value={draft[row.key]}
                    disabled={readOnly}
                    onChange={(e) => setDraft({ ...draft, [row.key]: e.target.value })}
                  >
                    <option value="">— not in this dataset —</option>
                    {data.fields.map((field) => (
                      <option key={field.name} value={field.name}>
                        {field.name}
                      </option>
                    ))}
                    {draft[row.key] && !data.fields.some((f) => f.name === draft[row.key]) ? (
                      <option value={draft[row.key]}>{draft[row.key]} (not seen in the first records)</option>
                    ) : null}
                  </select>
                  {example ? <div className="muted com-example">e.g. {example}</div> : null}
                </td>
              </tr>
            );
          })}
          <tr>
            <th scope="row">
              <label htmlFor="com-separator">Several recipients are separated by</label>
              <div className="faint">a name that contains the separator would be split</div>
            </th>
            <td>
              <select
                id="com-separator"
                value={draft.recipients_separator}
                disabled={readOnly || !draft.recipients_field}
                onChange={(e) => setDraft({ ...draft, recipients_separator: e.target.value })}
              >
                {SEPARATORS.map((s) => (
                  <option key={s.label} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </td>
          </tr>
        </tbody>
      </table>
      <div className="faint">
        Field names are those seen in the first {formatCount(data.sampled)} record(s). Messages with the same thread
        identifier form a conversation; where a message has none, it is grouped with the messages that have the same
        participants, and the conversation says so.
      </div>
      <ErrorNote error={error} />
      <div className="row wrap">
        <button className="btn primary" disabled={readOnly || busy || !grouping} onClick={() => void save({ ...draft })}>
          Save profile and build conversations
        </button>
        <button className="btn" onClick={onCancel}>
          Back
        </button>
      </div>
      {active ? (
        <div className="row wrap com-remove">
          <label className="sr-only" htmlFor="com-reason">
            Reason for removing the profile
          </label>
          <input
            id="com-reason"
            type="text"
            placeholder="Reason for removing the profile (kept with it)"
            value={reason}
            maxLength={2000}
            onChange={(e) => setReason(e.target.value)}
          />
          <button
            className="btn small"
            disabled={readOnly || busy || !reason.trim()}
            onClick={() => void save({ status: "removed", reason })}
          >
            Remove profile
          </button>
        </div>
      ) : null}
      {data.history.length ? (
        <div>
          <strong>Versions</strong>
          <ul className="ent-history">
            {data.history.map((version) => (
              <li key={version.version}>
                <span>v{version.version}</span>
                <span>{version.status === "removed" ? `removed — ${version.reason}` : describe(version)}</span>
                <span className="muted">
                  {version.created_by_name} · {formatUtcSeconds(version.created_at)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

export function CommProfiles({
  caseUuid,
  status,
  onChanged,
  onClose,
}: {
  caseUuid: string;
  status: CommStatus | null;
  onChanged: () => void;
  onClose: () => void;
}) {
  const [editing, setEditing] = useState<number | null>(null);
  return (
    <Modal title="Conversation profiles" onClose={onClose} wide>
      {editing !== null ? (
        <ProfileForm
          caseUuid={caseUuid}
          datasetId={editing}
          onCancel={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            onChanged();
          }}
        />
      ) : (
        <div className="stack">
          <div className="muted">
            A dataset is read as communications only when you say which of its fields hold the sender, the recipients
            and so on. The profile is your statement, kept in versions in the audit log; the conversations are computed
            from it and can be rebuilt.
          </div>
          <table className="ent-table">
            <thead>
              <tr>
                <th>Dataset</th>
                <th className="num">Records</th>
                <th>Profile</th>
                <th>State</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {(status?.datasets ?? []).map((dataset) => {
                const active = dataset.profile && dataset.profile.status === "active" ? dataset.profile : null;
                return (
                  <tr key={dataset.dataset_id}>
                    <td>
                      {dataset.name}
                      {dataset.withdrawn ? <span className="badge warn"> Withdrawn</span> : null}
                    </td>
                    <td className="num">{formatCount(dataset.records)}</td>
                    <td>{active ? `v${active.version} · ${describe(active)}` : <span className="faint">—</span>}</td>
                    <td>
                      {BUILT_LABEL[dataset.built]}
                      {dataset.built === "current" ? (
                        <div className="muted">
                          {formatCount(dataset.threads)} conversation(s), {formatCount(dataset.messages)} message(s)
                          {dataset.without_thread ? `, ${formatCount(dataset.without_thread)} in none` : ""}
                          {dataset.cut_values ? `, ${formatCount(dataset.cut_values)} with a value cut short` : ""}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      <button className="btn small" onClick={() => setEditing(dataset.dataset_id)}>
                        {active ? "Change…" : "Set up…"}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {status && status.datasets.length === 0 ? <span className="muted">No dataset has been imported.</span> : null}
        </div>
      )}
    </Modal>
  );
}
