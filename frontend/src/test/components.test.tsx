import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Mapping, Segment, Validation } from "../api/types";
import { AnswerView, Legend, ReviewLabel } from "../components/AnswerView";
import { Snippet } from "../components/common";
import { MappingForm } from "../components/MappingForm";
import { Panes } from "../components/Panes";
import { originalEntries } from "../components/SourceViewer";
import { MARK_END, MARK_START } from "../lib/snippet";
import { prettyPayload } from "../pages/AuditPage";

function segment(partial: Partial<Segment> & { text: string }): Segment {
  return { start: 0, end: partial.text.length, status: "cited", labels: [], invalid_labels: [], unverified_quotes: [], ...partial };
}

function validation(segments: Segment[]): Validation {
  return {
    segments,
    used_labels: {},
    invalid_labels: {},
    unused_labels: [],
    summary: { cited: 0, uncited: 0, invalid_citation: 0, quote_not_found: 0, statements: 0, supported: 0, unsupported: 0 },
    method: "",
  };
}

describe("AnswerView", () => {
  const value = validation([
    segment({ text: "Mira sent the message [S1]. ", status: "cited", labels: ["S1"] }),
    segment({ text: "It was probably a threat. ", status: "uncited" }),
    segment({ text: "The call lasted an hour [S7].\n", status: "invalid_citation", invalid_labels: ["S7"] }),
    segment({ text: "\n", status: "structure" }),
    segment({ text: 'He wrote "bring the ledger" [S2].', status: "quote_not_found", labels: ["S2"], unverified_quotes: ["bring the ledger"] }),
  ]);

  it("marks each statement category distinctly, with text labels", () => {
    render(<AnswerView validation={value} />);
    const answer = screen.getByTestId("answer");
    const statuses = Array.from(answer.querySelectorAll("[data-status]")).map((el) => el.getAttribute("data-status"));
    expect(statuses).toEqual(["cited", "uncited", "invalid_citation", "quote_not_found"]);
    expect(answer.querySelectorAll(".seg.unsupported")).toHaveLength(3);
    expect(screen.getByText("no source")).toBeInTheDocument();
    expect(screen.getByText("invalid reference")).toBeInTheDocument();
    expect(screen.getByText("quote not found in cited source")).toBeInTheDocument();
  });

  it("renders valid citations as buttons and invalid ones as struck, non-clickable labels", async () => {
    const onCite = vi.fn();
    render(<AnswerView validation={value} onCite={onCite} selectedLabel="S2" />);
    const s1 = screen.getByRole("button", { name: /Source S1/ });
    await userEvent.click(s1);
    expect(onCite).toHaveBeenCalledWith("S1");
    expect(screen.getByRole("button", { name: /Source S2/ })).toHaveAttribute("aria-pressed", "true");
    expect(s1).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: /S7/ })).toBeNull();
    const invalid = screen.getByLabelText(/Invalid reference S7/);
    expect(invalid).toHaveClass("invalid");
    expect(invalid.tagName).toBe("SPAN");
  });

  it("preserves the answer text exactly, apart from the added notes", () => {
    render(<AnswerView validation={value} />);
    const answer = screen.getByTestId("answer");
    answer.querySelectorAll(".seg-note").forEach((note) => note.remove());
    expect(answer.textContent).toBe(value.segments.map((s) => s.text).join(""));
  });

  it("renders model output as plain text, never as markup or links", () => {
    const hostile = validation([
      segment({
        text: '<img src="http://example.invalid/x.png" onerror="alert(1)"> [click](http://example.invalid) **bold** <a href="http://example.invalid">link</a>',
        status: "uncited",
      }),
    ]);
    render(<AnswerView validation={hostile} />);
    const answer = screen.getByTestId("answer");
    expect(answer.querySelector("img")).toBeNull();
    expect(answer.querySelector("a")).toBeNull();
    expect(answer.querySelector("strong")).toBeNull();
    expect(answer.textContent).toContain('<img src="http://example.invalid/x.png"');
    expect(answer.textContent).toContain("**bold**");
  });

  it("shows the review state as a label", () => {
    const { rerender } = render(<ReviewLabel status="unreviewed" />);
    expect(screen.getByText(/AI-generated — requires examiner review/i)).toBeInTheDocument();
    rerender(<ReviewLabel status="confirmed" />);
    expect(screen.getByText(/Examiner-confirmed/i)).toBeInTheDocument();
    expect(screen.queryByText(/requires examiner review/i)).toBeNull();
    rerender(<ReviewLabel status="rejected" />);
    expect(screen.getByText(/rejected by examiner/i)).toBeInTheDocument();
  });

  it("has a legend naming the four categories", () => {
    render(<Legend />);
    const legend = screen.getByLabelText("Legend");
    for (const name of ["Evidence", "AI-generated", "Unsupported", "Examiner-confirmed"]) {
      expect(within(legend).getAllByText(name, { exact: false }).length).toBeGreaterThan(0);
    }
  });
});

describe("Snippet", () => {
  it("wraps matches in <mark> and keeps everything else as text", () => {
    const { container } = render(
      <div>
        <Snippet text={`see ${MARK_START}<b>ledger</b>${MARK_END} now`} />
      </div>,
    );
    const marks = container.querySelectorAll("mark");
    expect(marks).toHaveLength(1);
    expect(marks[0].textContent).toBe("<b>ledger</b>");
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toBe("see <b>ledger</b> now");
  });
});

describe("Panes (resizable splitter)", () => {
  beforeEach(() => localStorage.clear());

  const panes = [
    { id: "left", label: "Filters", width: 260, min: 200, max: 400, content: <div>left</div> },
    { id: "mid", label: "Results", content: <div>mid</div> },
    { id: "right", label: "Viewer", width: 420, min: 300, max: 600, content: <div>right</div> },
  ];

  it("renders one separator per fixed pane with ARIA values", () => {
    render(<Panes storageKey="t1" panes={panes} />);
    const separators = screen.getAllByRole("separator");
    expect(separators).toHaveLength(2);
    expect(separators[0]).toHaveAttribute("aria-valuenow", "260");
    expect(separators[0]).toHaveAttribute("aria-valuemin", "200");
    expect(separators[0]).toHaveAttribute("aria-valuemax", "400");
    expect(separators[0]).toHaveAttribute("aria-orientation", "vertical");
    expect(separators[1]).toHaveAttribute("aria-valuenow", "420");
    expect(screen.getByLabelText("Filters")).toHaveStyle({ width: "260px" });
  });

  it("resizes with the arrow keys and clamps to the limits", () => {
    render(<Panes storageKey="t2" panes={panes} />);
    const [left, right] = screen.getAllByRole("separator");
    fireEvent.keyDown(left, { key: "ArrowRight" });
    expect(left).toHaveAttribute("aria-valuenow", "276");
    fireEvent.keyDown(left, { key: "End" });
    expect(left).toHaveAttribute("aria-valuenow", "400");
    fireEvent.keyDown(left, { key: "Home" });
    expect(left).toHaveAttribute("aria-valuenow", "200");
    // The right-hand pane grows when its splitter moves left.
    fireEvent.keyDown(right, { key: "ArrowLeft" });
    expect(right).toHaveAttribute("aria-valuenow", "436");
  });

  it("resizes by dragging and remembers the width", () => {
    const { unmount } = render(<Panes storageKey="t3" panes={panes} />);
    const [left] = screen.getAllByRole("separator");
    // jsdom has no PointerEvent constructor; a MouseEvent of the same type carries clientX.
    const pointer = (type: string, clientX: number) =>
      fireEvent(left, new MouseEvent(type, { bubbles: true, cancelable: true, clientX }));
    pointer("pointerdown", 260);
    pointer("pointermove", 310);
    pointer("pointerup", 310);
    expect(left).toHaveAttribute("aria-valuenow", "310");
    // Movement after release is ignored.
    pointer("pointermove", 380);
    expect(left).toHaveAttribute("aria-valuenow", "310");
    unmount();
    render(<Panes storageKey="t3" panes={panes} />);
    expect(screen.getAllByRole("separator")[0]).toHaveAttribute("aria-valuenow", "310");
  });
});

const baseMapping: Mapping = {
  artifact_type: "record",
  artifact_type_field: null,
  timestamp_field: "Timestamp",
  extra_timestamp_fields: [],
  title_field: null,
  actor_field: "From",
  recipients_field: null,
  original_id_field: null,
  original_path_field: null,
  exclude_from_text: [],
  timestamps: { timezone: "unknown", date_order: "auto", epoch: "auto" },
};
const fields = ["Message ID", "Timestamp", "From", "To", "Body", "Read At"];

function MappingHarness({ onChange }: { onChange: (m: Mapping) => void }) {
  const [mapping, setMapping] = useState(baseMapping);
  return (
    <MappingForm
      fields={fields}
      mapping={mapping}
      onChange={(next) => {
        setMapping(next);
        onChange(next);
      }}
    />
  );
}

describe("MappingForm", () => {
  it("shows the current mapping and offers every field for each role", () => {
    render(<MappingForm fields={fields} mapping={baseMapping} onChange={() => undefined} />);
    expect(screen.getByLabelText("Primary timestamp")).toHaveValue("Timestamp");
    expect(screen.getByLabelText("Actor / sender")).toHaveValue("From");
    expect(screen.getByLabelText("Recipients")).toHaveValue("");
    const options = within(screen.getByLabelText("Recipients")).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["— not mapped —", ...fields]);
  });

  it("emits a new mapping when a role is assigned or cleared", async () => {
    const onChange = vi.fn();
    render(<MappingHarness onChange={onChange} />);
    await userEvent.selectOptions(screen.getByLabelText("Recipients"), "To");
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ recipients_field: "To", actor_field: "From" }));
    await userEvent.selectOptions(screen.getByLabelText("Actor / sender"), "");
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ actor_field: null, recipients_field: "To" }));
  });

  it("sets the time zone from the quick picks and free text", async () => {
    const onChange = vi.fn();
    render(<MappingHarness onChange={onChange} />);
    expect(screen.getByRole("button", { name: "unknown" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "UTC" }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ timestamps: { timezone: "UTC", date_order: "auto", epoch: "auto" } }),
    );
    const input = screen.getByLabelText("Time zone of values without an offset");
    await userEvent.clear(input);
    await userEvent.type(input, "Europe/Berlin");
    expect(onChange.mock.lastCall?.[0].timestamps.timezone).toBe("Europe/Berlin");
    expect(screen.getByRole("button", { name: "UTC" })).toHaveAttribute("aria-pressed", "false");
  });

  it("changes date order and epoch mode", async () => {
    const onChange = vi.fn();
    render(<MappingHarness onChange={onChange} />);
    await userEvent.selectOptions(screen.getByLabelText("Day / month order"), "DMY");
    await userEvent.selectOptions(screen.getByLabelText("Numeric timestamps"), "milliseconds");
    expect(onChange.mock.lastCall?.[0].timestamps).toEqual({ timezone: "unknown", date_order: "DMY", epoch: "milliseconds" });
  });

  it("toggles extra timestamp fields and text exclusions", async () => {
    const onChange = vi.fn();
    render(<MappingHarness onChange={onChange} />);
    const extra = screen.getByRole("group", { name: "Additional timestamp fields" });
    // The primary timestamp field is not offered as an extra one.
    expect(within(extra).queryByLabelText("Timestamp")).toBeNull();
    await userEvent.click(within(extra).getByLabelText("Read At"));
    expect(onChange.mock.lastCall?.[0].extra_timestamp_fields).toEqual(["Read At"]);
    await userEvent.click(screen.getByLabelText("Exclude Message ID from searchable text"));
    expect(onChange.mock.lastCall?.[0].exclude_from_text).toEqual(["Message ID"]);
    await userEvent.click(screen.getByLabelText("Exclude Message ID from searchable text"));
    expect(onChange.mock.lastCall?.[0].exclude_from_text).toEqual([]);
  });

  it("keeps and flags a mapped field that is missing from the file", () => {
    render(
      <MappingForm
        fields={fields}
        mapping={{ ...baseMapping, title_field: "Subject" }}
        onChange={() => undefined}
        missingFields={["Subject"]}
      />,
    );
    expect(screen.getByLabelText("Title / subject")).toHaveValue("Subject");
    expect(screen.getByRole("alert")).toHaveTextContent("Subject");
  });
});

describe("viewer helpers", () => {
  it("lists original fields in order and keeps values verbatim", () => {
    expect(originalEntries({ Body: "  two  spaces\n", N: 5, Nested: { a: 1 }, Empty: null })).toEqual([
      ["Body", "  two  spaces\n"],
      ["N", "5"],
      ["Nested", '{\n  "a": 1\n}'],
      ["Empty", ""],
    ]);
    expect(originalEntries("bare")).toEqual([["(value)", "bare"]]);
  });

  it("pretty-prints audit payloads and tolerates non-JSON", () => {
    expect(prettyPayload('{"a":1}')).toBe('{\n  "a": 1\n}');
    expect(prettyPayload("not json")).toBe("not json");
    expect(prettyPayload(null)).toBe("");
  });
});
