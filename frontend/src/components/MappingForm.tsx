// Column mapping for the import wizard. The examiner decides which source field plays
// which role; nothing here assumes the layout of any particular tool's export.

import type { Mapping, TimestampOptions } from "../api/types";

type RoleKey =
  | "timestamp_field"
  | "title_field"
  | "actor_field"
  | "recipients_field"
  | "original_id_field"
  | "original_path_field"
  | "artifact_type_field";

const ROLES: { key: RoleKey; label: string; hint: string }[] = [
  { key: "timestamp_field", label: "Primary timestamp", hint: "Used for ordering and date filters" },
  { key: "title_field", label: "Title / subject", hint: "" },
  { key: "actor_field", label: "Actor / sender", hint: "" },
  { key: "recipients_field", label: "Recipients", hint: "" },
  { key: "original_id_field", label: "Original ID", hint: "Identifier used by the source" },
  { key: "original_path_field", label: "Original path", hint: "" },
  { key: "artifact_type_field", label: "Artifact type from field", hint: "Overrides the fixed type per record" },
];

const EPOCHS: TimestampOptions["epoch"][] = [
  "auto",
  "seconds",
  "milliseconds",
  "microseconds",
  "nanoseconds",
  "webkit",
  "cocoa",
  "filetime",
  "none",
];

function toggle(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((item) => item !== value) : [...list, value];
}

export function MappingForm({
  fields,
  mapping,
  onChange,
  missingFields = [],
}: {
  fields: string[];
  mapping: Mapping;
  onChange: (next: Mapping) => void;
  missingFields?: string[];
}) {
  const set = (patch: Partial<Mapping>) => onChange({ ...mapping, ...patch });
  const setTs = (patch: Partial<TimestampOptions>) =>
    onChange({ ...mapping, timestamps: { ...mapping.timestamps, ...patch } });
  const tz = mapping.timestamps.timezone;

  return (
    <div className="stack">
      <div className="form-grid">
        <div className="field">
          <label htmlFor="map-artifact-type">Artifact type (fixed)</label>
          <input
            id="map-artifact-type"
            type="text"
            value={mapping.artifact_type}
            onChange={(e) => set({ artifact_type: e.target.value })}
          />
          <span className="hint">Your label for these records, e.g. message, call, web_visit</span>
        </div>
        {ROLES.map((role) => {
          const current = mapping[role.key] ?? "";
          const unknown = current !== "" && !fields.includes(current);
          return (
            <div className="field" key={role.key}>
              <label htmlFor={`map-${role.key}`}>{role.label}</label>
              <select
                id={`map-${role.key}`}
                value={current}
                onChange={(e) => set({ [role.key]: e.target.value || null } as Partial<Mapping>)}
              >
                <option value="">— not mapped —</option>
                {unknown ? <option value={current}>{current} (not in this file)</option> : null}
                {fields.map((field) => (
                  <option key={field} value={field}>
                    {field}
                  </option>
                ))}
              </select>
              {role.hint ? <span className="hint">{role.hint}</span> : null}
            </div>
          );
        })}
      </div>

      {missingFields.length > 0 ? (
        <div className="note warn" role="alert">
          <div>Mapped fields not present in this file: {missingFields.join(", ")}</div>
        </div>
      ) : null}

      <div className="form-grid">
        <div className="field">
          <label htmlFor="map-tz">Time zone of values without an offset</label>
          <div className="row" style={{ gap: 4 }}>
            <input
              id="map-tz"
              type="text"
              value={tz}
              placeholder="unknown, UTC, or e.g. Europe/Berlin"
              onChange={(e) => setTs({ timezone: e.target.value })}
              style={{ flex: 1 }}
            />
            <button
              type="button"
              className={`btn small${tz === "unknown" ? " active" : ""}`}
              aria-pressed={tz === "unknown"}
              onClick={() => setTs({ timezone: "unknown" })}
            >
              unknown
            </button>
            <button
              type="button"
              className={`btn small${tz === "UTC" ? " active" : ""}`}
              aria-pressed={tz === "UTC"}
              onClick={() => setTs({ timezone: "UTC" })}
            >
              UTC
            </button>
          </div>
          <span className="hint">
            {tz === "unknown"
              ? "Values without an offset are kept as written and marked “zone unknown”."
              : "Your assumption is recorded with every converted timestamp."}
          </span>
        </div>
        <div className="field">
          <label htmlFor="map-order">Day / month order</label>
          <select
            id="map-order"
            value={mapping.timestamps.date_order}
            onChange={(e) => setTs({ date_order: e.target.value as TimestampOptions["date_order"] })}
          >
            <option value="auto">auto — ambiguous dates are not normalised</option>
            <option value="MDY">month first (MDY)</option>
            <option value="DMY">day first (DMY)</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="map-epoch">Numeric timestamps</label>
          <select
            id="map-epoch"
            value={mapping.timestamps.epoch}
            onChange={(e) => setTs({ epoch: e.target.value as TimestampOptions["epoch"] })}
          >
            {EPOCHS.map((epoch) => (
              <option key={epoch} value={epoch}>
                {epoch}
              </option>
            ))}
          </select>
        </div>
      </div>

      <fieldset style={{ border: "1px solid var(--border)", borderRadius: 3, margin: 0 }}>
        <legend className="muted">Additional timestamp fields</legend>
        <div className="row wrap">
          {fields
            .filter((field) => field !== mapping.timestamp_field)
            .map((field) => (
              <label className="check" key={field}>
                <input
                  type="checkbox"
                  checked={mapping.extra_timestamp_fields.includes(field)}
                  onChange={() => set({ extra_timestamp_fields: toggle(mapping.extra_timestamp_fields, field) })}
                />
                {field}
              </label>
            ))}
        </div>
      </fieldset>

      <fieldset style={{ border: "1px solid var(--border)", borderRadius: 3, margin: 0 }}>
        <legend className="muted">Leave out of searchable text (still stored in the record)</legend>
        <div className="row wrap">
          {fields.map((field) => (
            <label className="check" key={field}>
              <input
                type="checkbox"
                aria-label={`Exclude ${field} from searchable text`}
                checked={mapping.exclude_from_text.includes(field)}
                onChange={() => set({ exclude_from_text: toggle(mapping.exclude_from_text, field) })}
              />
              {field}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}
