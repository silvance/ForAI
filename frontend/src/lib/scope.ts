// Filter state shared by Search and AI Analysis, and its conversion to the API Scope.

import type { MetadataCondition, Scope } from "../api/types";

export interface FilterState {
  datasetIds: number[];
  evidenceItemIds: number[];
  artifactTypes: string[];
  dateFrom: string;
  dateTo: string;
  includeUndated: boolean;
  flaggedOnly: boolean;
  bookmarkedOnly: boolean;
  excludeDuplicates: boolean;
  metadata: MetadataCondition[];
}

export const emptyFilters: FilterState = {
  datasetIds: [],
  evidenceItemIds: [],
  artifactTypes: [],
  dateFrom: "",
  dateTo: "",
  includeUndated: false,
  flaggedOnly: false,
  bookmarkedOnly: false,
  excludeDuplicates: false,
  metadata: [],
};

export const METADATA_COLUMNS = [
  "actor",
  "recipients",
  "title",
  "original_id",
  "original_path",
  "artifact_type",
  "source_locator",
  "ts_status",
];

export function isValidMetadataField(field: string): boolean {
  if (METADATA_COLUMNS.includes(field)) return true;
  return field.startsWith("original.") && field.length > 9 && !field.includes('"');
}

/** Only restrictions that are actually set are sent; an empty scope means "whole case". */
export function buildScope(state: FilterState): Scope {
  const scope: Scope = {};
  if (state.datasetIds.length) scope.dataset_ids = [...state.datasetIds];
  if (state.evidenceItemIds.length) scope.evidence_item_ids = [...state.evidenceItemIds];
  if (state.artifactTypes.length) scope.artifact_types = [...state.artifactTypes];
  const from = state.dateFrom.trim();
  const to = state.dateTo.trim();
  if (from) scope.date_from = from;
  if (to) scope.date_to = to;
  if ((from || to) && state.includeUndated) scope.include_undated = true;
  if (state.flaggedOnly) scope.flagged_only = true;
  if (state.bookmarkedOnly) scope.bookmarked_only = true;
  if (state.excludeDuplicates) scope.exclude_duplicates = true;
  const metadata = state.metadata
    .map((c) => ({ field: c.field.trim(), op: c.op, value: c.op === "exists" ? "" : c.value }))
    .filter((c) => isValidMetadataField(c.field) && (c.op === "exists" || c.value !== ""));
  if (metadata.length) scope.metadata = metadata;
  return scope;
}

export function activeFilterCount(state: FilterState): number {
  return Object.keys(buildScope(state)).filter((k) => k !== "include_undated").length;
}

export function describeScope(state: FilterState): string {
  const n = activeFilterCount(state);
  return n === 0 ? "Whole case (no filters)" : `${n} filter${n === 1 ? "" : "s"} active`;
}
