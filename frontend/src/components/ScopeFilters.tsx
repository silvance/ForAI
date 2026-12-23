// Filter controls shared by Search and AI Analysis. They only ever narrow the scope the
// examiner chose; nothing is excluded unless a control here says so.

import type { Facets, MetadataCondition } from "../api/types";
import { formatCount } from "../lib/format";
import { METADATA_COLUMNS, activeFilterCount, emptyFilters, isValidMetadataField, type FilterState } from "../lib/scope";
import { Icon } from "./Icon";

function toggle<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter((item) => item !== value) : [...list, value];
}

export function ScopeFilters({
  facets,
  value,
  onChange,
  idPrefix = "f",
  hideDates = false,
}: {
  facets: Facets | null;
  value: FilterState;
  onChange: (next: FilterState) => void;
  idPrefix?: string;
  /** For a view that has its own period control (the timeline). */
  hideDates?: boolean;
}) {
  const set = (patch: Partial<FilterState>) => onChange({ ...value, ...patch });
  const hasDate = Boolean(value.dateFrom || value.dateTo);
  const setCondition = (index: number, patch: Partial<MetadataCondition>) =>
    set({ metadata: value.metadata.map((c, i) => (i === index ? { ...c, ...patch } : c)) });
  const active = activeFilterCount(value);

  return (
    <div>
      <div className="filter-group row">
        <span className="muted">
          {active === 0 ? "No filters — whole case" : `${active} filter${active === 1 ? "" : "s"} active`}
        </span>
        <span className="spacer" />
        <button className="btn small" disabled={active === 0} onClick={() => onChange(emptyFilters)}>
          Clear
        </button>
      </div>

      <div className="filter-group" role="group" aria-label="Datasets">
        <h3>Datasets</h3>
        <div className="filter-list">
          {(facets?.datasets ?? []).length === 0 ? <span className="faint">No datasets yet.</span> : null}
          {(facets?.datasets ?? []).map((dataset) => (
            <label className="check" key={dataset.id}>
              <input
                type="checkbox"
                checked={value.datasetIds.includes(dataset.id)}
                onChange={() => set({ datasetIds: toggle(value.datasetIds, dataset.id) })}
              />
              <span className="truncate" title={dataset.name}>
                {dataset.name}
              </span>
              {dataset.withdrawn ? <span className="badge warn">withdrawn</span> : null}
              <span className="count">{formatCount(dataset.record_count)}</span>
            </label>
          ))}
        </div>
      </div>

      <div className="filter-group" role="group" aria-label="Evidence items">
        <h3>Evidence items</h3>
        <div className="filter-list">
          {(facets?.evidence_items ?? []).length === 0 ? <span className="faint">None recorded.</span> : null}
          {(facets?.evidence_items ?? []).map((item) => (
            <label className="check" key={item.id}>
              <input
                type="checkbox"
                checked={value.evidenceItemIds.includes(item.id)}
                onChange={() => set({ evidenceItemIds: toggle(value.evidenceItemIds, item.id) })}
              />
              <span className="mono nowrap">{item.evidence_number}</span>
              <span className="truncate muted" title={item.description}>
                {item.description}
              </span>
            </label>
          ))}
        </div>
      </div>

      <div className="filter-group" role="group" aria-label="Artifact types">
        <h3>Artifact types</h3>
        <div className="filter-list">
          {(facets?.artifact_types ?? []).length === 0 ? <span className="faint">No records yet.</span> : null}
          {(facets?.artifact_types ?? []).map((type) => (
            <label className="check" key={type.value}>
              <input
                type="checkbox"
                checked={value.artifactTypes.includes(type.value)}
                onChange={() => set({ artifactTypes: toggle(value.artifactTypes, type.value) })}
              />
              <span className="truncate">{type.value}</span>
              <span className="count">{formatCount(type.count)}</span>
            </label>
          ))}
        </div>
      </div>

      {hideDates ? null : (
      <div className="filter-group" role="group" aria-label="Date range">
        <h3>Date range (UTC)</h3>
        <div className="stack" style={{ gap: 6 }}>
          <div className="row">
            <label className="sr-only" htmlFor={`${idPrefix}-from`}>
              From date
            </label>
            <input
              id={`${idPrefix}-from`}
              type="date"
              value={value.dateFrom}
              onChange={(e) => set({ dateFrom: e.target.value })}
              style={{ flex: 1 }}
            />
            <span className="muted">to</span>
            <label className="sr-only" htmlFor={`${idPrefix}-to`}>
              To date
            </label>
            <input
              id={`${idPrefix}-to`}
              type="date"
              value={value.dateTo}
              onChange={(e) => set({ dateTo: e.target.value })}
              style={{ flex: 1 }}
            />
          </div>
          {facets?.date_range.min ? (
            <span className="faint">
              Records span {facets.date_range.min.slice(0, 10)} to {(facets.date_range.max ?? "").slice(0, 10)}
            </span>
          ) : null}
          <label className="check" title="Records without a normalised timestamp cannot match a date range.">
            <input
              type="checkbox"
              checked={value.includeUndated}
              disabled={!hasDate}
              onChange={(e) => set({ includeUndated: e.target.checked })}
            />
            Include records with no usable timestamp
          </label>
          {hasDate && !value.includeUndated ? (
            <span className="faint">
              Undated records are left out while a date range is set; the result header states how many.
            </span>
          ) : null}
        </div>
      </div>
      )}

      <div className="filter-group" role="group" aria-label="Record flags">
        <h3>Record flags</h3>
        <div className="stack" style={{ gap: 4 }}>
          <label className="check">
            <input
              type="checkbox"
              checked={value.flaggedOnly}
              onChange={(e) => set({ flaggedOnly: e.target.checked })}
            />
            Flagged only (instruction-like text)
            <span className="count">{formatCount(facets?.totals.flagged)}</span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={value.bookmarkedOnly}
              onChange={(e) => set({ bookmarkedOnly: e.target.checked })}
            />
            Bookmarked only
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={value.excludeDuplicates}
              onChange={(e) => set({ excludeDuplicates: e.target.checked })}
            />
            Exclude same-content duplicates
            <span className="count">{formatCount(facets?.totals.duplicates)}</span>
          </label>
        </div>
      </div>

      <div className="filter-group" role="group" aria-label="Metadata conditions">
        <h3>
          Metadata conditions
          <span className="spacer" />
          <button
            className="btn small"
            onClick={() => set({ metadata: [...value.metadata, { field: "actor", op: "contains", value: "" }] })}
          >
            <Icon name="plus" /> Add
          </button>
        </h3>
        <datalist id={`${idPrefix}-fields`}>
          {METADATA_COLUMNS.map((name) => (
            <option key={name} value={name} />
          ))}
        </datalist>
        <div className="stack" style={{ gap: 6 }}>
          {value.metadata.length === 0 ? (
            <span className="faint">
              Match a normalised field, or an original field as <code>original.Name</code>.
            </span>
          ) : null}
          {value.metadata.map((condition, index) => (
            <div className="row" key={index} style={{ gap: 4 }}>
              <input
                type="text"
                aria-label={`Condition ${index + 1} field`}
                list={`${idPrefix}-fields`}
                value={condition.field}
                onChange={(e) => setCondition(index, { field: e.target.value })}
                style={{ flex: 1.1, borderColor: isValidMetadataField(condition.field.trim()) ? undefined : "var(--danger)" }}
              />
              <select
                aria-label={`Condition ${index + 1} operator`}
                value={condition.op}
                onChange={(e) => setCondition(index, { op: e.target.value as MetadataCondition["op"] })}
              >
                <option value="contains">contains</option>
                <option value="eq">equals</option>
                <option value="exists">has a value</option>
              </select>
              {condition.op === "exists" ? null : (
                <input
                  type="text"
                  aria-label={`Condition ${index + 1} value`}
                  value={condition.value}
                  onChange={(e) => setCondition(index, { value: e.target.value })}
                  style={{ flex: 1 }}
                />
              )}
              <button
                className="btn small ghost"
                aria-label={`Remove condition ${index + 1}`}
                onClick={() => set({ metadata: value.metadata.filter((_, i) => i !== index) })}
              >
                <Icon name="x" />
              </button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
