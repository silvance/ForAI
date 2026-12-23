import { describe, expect, it } from "vitest";

import { normaliseLabel, tokenizeSegment } from "../lib/citations";
import { describeTsStatus, formatBytes, formatUtc, percent, shortHash } from "../lib/format";
import { buildHash, parseHash } from "../lib/router";
import { activeFilterCount, buildScope, emptyFilters, isValidMetadataField, type FilterState } from "../lib/scope";
import { interpretKey } from "../lib/shortcuts";
import { MARK_END, MARK_START, splitSnippet, stripMarkers } from "../lib/snippet";

describe("snippet highlighter", () => {
  it("splits on the control-character markers", () => {
    expect(splitSnippet(`meet at ${MARK_START}harbor${MARK_END} tonight`)).toEqual([
      { text: "meet at ", match: false },
      { text: "harbor", match: true },
      { text: " tonight", match: false },
    ]);
  });

  it("handles several and adjacent matches", () => {
    const parts = splitSnippet(`${MARK_START}a${MARK_END}${MARK_START}b${MARK_END} c ${MARK_START}d${MARK_END}`);
    expect(parts.filter((p) => p.match).map((p) => p.text)).toEqual(["a", "b", "d"]);
  });

  it("tolerates unbalanced markers and empty input", () => {
    expect(splitSnippet(`x ${MARK_START}open`)).toEqual([
      { text: "x ", match: false },
      { text: "open", match: true },
    ]);
    expect(splitSnippet(`stray${MARK_END} end`)).toEqual([
      { text: "stray", match: false },
      { text: " end", match: false },
    ]);
    expect(splitSnippet("")).toEqual([]);
    expect(splitSnippet(null)).toEqual([]);
  });

  it("keeps markup-looking text as text", () => {
    const parts = splitSnippet(`<b>${MARK_START}<script>${MARK_END}</b>`);
    expect(parts.map((p) => p.text).join("")).toBe("<b><script></b>");
    expect(stripMarkers(`a${MARK_START}b${MARK_END}c`)).toBe("abc");
  });
});

describe("scope builder", () => {
  it("produces an empty scope when nothing is set", () => {
    expect(buildScope(emptyFilters)).toEqual({});
    expect(activeFilterCount(emptyFilters)).toBe(0);
  });

  it("includes only the restrictions that are set", () => {
    const state: FilterState = {
      ...emptyFilters,
      datasetIds: [2, 5],
      artifactTypes: ["message"],
      dateFrom: "2025-03-01",
      flaggedOnly: true,
    };
    expect(buildScope(state)).toEqual({
      dataset_ids: [2, 5],
      artifact_types: ["message"],
      date_from: "2025-03-01",
      flagged_only: true,
    });
    expect(activeFilterCount(state)).toBe(4);
  });

  it("sends include_undated only together with a date range", () => {
    expect(buildScope({ ...emptyFilters, includeUndated: true })).toEqual({});
    expect(buildScope({ ...emptyFilters, includeUndated: true, dateTo: "2025-04-01" })).toEqual({
      date_to: "2025-04-01",
      include_undated: true,
    });
  });

  it("never asks for withdrawn datasets", () => {
    const scope = buildScope({ ...emptyFilters, datasetIds: [1], excludeDuplicates: true, evidenceItemIds: [3] });
    expect(scope.include_withdrawn).toBeUndefined();
    expect(scope).toEqual({ dataset_ids: [1], evidence_item_ids: [3], exclude_duplicates: true });
  });

  it("drops incomplete or invalid metadata conditions", () => {
    const scope = buildScope({
      ...emptyFilters,
      metadata: [
        { field: "actor", op: "contains", value: "mira" },
        { field: "actor", op: "eq", value: "" },
        { field: " original.Thread ", op: "exists", value: "ignored" },
        { field: "not_a_column", op: "eq", value: "x" },
        { field: "original.", op: "eq", value: "x" },
      ],
    });
    expect(scope.metadata).toEqual([
      { field: "actor", op: "contains", value: "mira" },
      { field: "original.Thread", op: "exists", value: "" },
    ]);
  });

  it("validates metadata field names", () => {
    expect(isValidMetadataField("ts_status")).toBe(true);
    expect(isValidMetadataField("original.Message ID")).toBe(true);
    expect(isValidMetadataField('original.a"b')).toBe(false);
    expect(isValidMetadataField("search_text")).toBe(false);
  });
});

describe("hash router", () => {
  it("parses paths and query parameters", () => {
    expect(parseHash("")).toEqual({ path: "/", params: {} });
    expect(parseHash("#/")).toEqual({ path: "/", params: {} });
    expect(parseHash("#/search")).toEqual({ path: "/search", params: {} });
    expect(parseHash("#/search?a=12&q=a%20b")).toEqual({ path: "/search", params: { a: "12", q: "a b" } });
    expect(parseHash("#analysis/")).toEqual({ path: "/analysis", params: {} });
  });

  it("builds hashes and skips empty parameters", () => {
    expect(buildHash("/search")).toBe("#/search");
    expect(buildHash("/search", { a: 5, q: "", x: undefined, y: null })).toBe("#/search?a=5");
    expect(buildHash("audit")).toBe("#/audit");
  });

  it("round-trips", () => {
    const hash = buildHash("/analysis", { c: 3, label: "S1 & S2" });
    expect(parseHash(hash)).toEqual({ path: "/analysis", params: { c: "3", label: "S1 & S2" } });
  });
});

describe("citation tokenizer", () => {
  it("splits text and labels and marks validity", () => {
    const tokens = tokenizeSegment({ text: "They met at the pier [S1, S9].", labels: ["S1"], invalid_labels: ["S9"] });
    expect(tokens).toEqual([
      { kind: "text", text: "They met at the pier " },
      { kind: "text", text: "[" },
      { kind: "cite", label: "S1", valid: true },
      { kind: "text", text: ", " },
      { kind: "cite", label: "S9", valid: false },
      { kind: "text", text: "]" },
      { kind: "text", text: "." },
    ]);
  });

  it("recognises full-width brackets, ranges and lower case", () => {
    const tokens = tokenizeSegment({ text: "A 【s2】 and [S3-S5]", labels: ["S2", "S3", "S4", "S5"], invalid_labels: [] });
    expect(tokens.filter((t) => t.kind === "cite")).toEqual([
      { kind: "cite", label: "S2", valid: true },
      { kind: "cite", label: "S3", valid: true },
      { kind: "cite", label: "S5", valid: true },
    ]);
    expect(tokens.map((t) => (t.kind === "text" ? t.text : t.label)).join("")).toBe("A 【S2】 and [S3-S5]");
  });

  it("leaves text that is not a citation untouched", () => {
    expect(tokenizeSegment({ text: "See [1] and S1 and [Sx].", labels: [], invalid_labels: [] })).toEqual([
      { kind: "text", text: "See [1] and S1 and [Sx]." },
    ]);
    expect(normaliseLabel("s07")).toBe("S7");
  });
});

describe("format helpers", () => {
  it("formats UTC timestamps without inventing precision", () => {
    expect(formatUtc("2025-03-14T12:00:00.000000Z")).toBe("2025-03-14 12:00:00Z");
    expect(formatUtc("2025-03-14T12:00:00.250000Z")).toBe("2025-03-14 12:00:00.25Z");
    expect(formatUtc(null)).toBe("");
    expect(formatUtc("not a date")).toBe("not a date");
  });

  it("describes timestamp certainty in plain language", () => {
    expect(describeTsStatus("assumed_tz", "Europe/Berlin")).toBe("zone assumed by examiner: Europe/Berlin");
    expect(describeTsStatus("unknown_tz", null)).toBe("no time zone in source — ordered as if UTC");
    expect(describeTsStatus("ambiguous", null)).toContain("not normalised");
    expect(describeTsStatus("unparsed", null)).toContain("not normalised");
  });

  it("formats sizes, hashes and percentages", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(null)).toBe("—");
    expect(shortHash("abcdef0123456789", 6)).toBe("abcdef…");
    expect(percent(5, 0)).toBe(0);
    expect(percent(150, 100)).toBe(100);
  });
});

describe("keyboard shortcut interpreter", () => {
  it("maps g-then-letter to navigation", () => {
    expect(interpretKey("g", false)).toEqual({ type: "pending-g" });
    expect(interpretKey("s", true)).toEqual({ type: "navigate", path: "/search" });
    expect(interpretKey("l", true)).toEqual({ type: "navigate", path: "/audit" });
    expect(interpretKey("t", true)).toEqual({ type: "navigate", path: "/settings" });
    expect(interpretKey("z", true)).toBeNull();
  });

  it("maps single keys", () => {
    expect(interpretKey("/", false)).toEqual({ type: "focus-search" });
    expect(interpretKey("?", false)).toEqual({ type: "help" });
    expect(interpretKey("j", false)).toEqual({ type: "row", delta: 1 });
    expect(interpretKey("ArrowUp", false)).toEqual({ type: "row", delta: -1 });
    expect(interpretKey("s", false)).toBeNull();
  });
});
