import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { changedOptions, ImporterOptions } from "../components/ImporterOptions";

afterEach(cleanup);

function show(options: Record<string, unknown>, choices: Record<string, unknown> = {}) {
  const onChange = vi.fn();
  render(<ImporterOptions options={options} choices={choices} onChange={onChange} />);
  return onChange;
}

describe("the options of an importer", () => {
  it("shows a delimited text file's options and counts the header row from 1", async () => {
    const onChange = show(
      { encoding: "utf-8", delimiter: ";", header_row: 0, has_header: true },
      { encoding: ["cp1252", "utf-8"], delimiter: [",", ";"] },
    );
    expect((screen.getByLabelText("Text encoding") as HTMLSelectElement).value).toBe("utf-8");
    expect((screen.getByLabelText("Delimiter") as HTMLSelectElement).value).toBe(";");
    // The importer skips 0 lines before the header: that is line 1 to a person.
    const row = screen.getByLabelText("Header row (line number)") as HTMLInputElement;
    expect(row.value).toBe("1");
    fireEvent.change(row, { target: { value: "3" } });
    expect(onChange).toHaveBeenLastCalledWith("header_row", 2);
    // Nothing is sent for a number that is no row.
    onChange.mockClear();
    fireEvent.change(row, { target: { value: "0" } });
    fireEvent.change(row, { target: { value: "" } });
    fireEvent.change(row, { target: { value: "-4" } });
    expect(onChange).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText("File has a header row"));
    expect(onChange).toHaveBeenLastCalledWith("has_header", false);
    expect(screen.queryByLabelText("Structure")).toBeNull();
    expect(screen.queryByLabelText("Sheet")).toBeNull();
  });

  it("shows only what the importer has: a table, a sheet, a unit, a kind of mail file", async () => {
    const hostile = '<img src=x onerror="alert(1)">';
    let onChange = show({ table: "messages" }, { table: ["messages", hostile, "settings"] });
    expect(screen.queryByLabelText("Text encoding")).toBeNull();
    expect(screen.queryByLabelText("Delimiter")).toBeNull();
    const table = screen.getByLabelText("Table") as HTMLSelectElement;
    // A table's name comes from the file: it is shown as text, never as markup.
    expect([...table.options].map((o) => o.textContent)).toEqual(["messages", hostile, "settings"]);
    expect(document.querySelector("img")).toBeNull();
    await userEvent.selectOptions(table, hostile);
    expect(onChange).toHaveBeenLastCalledWith("table", hostile);
    cleanup();

    onChange = show({ sheet: "Calls", has_header: true, header_row: 2 }, { sheet: ["Calls", "Notes"] });
    expect((screen.getByLabelText("Header row (row number)") as HTMLInputElement).value).toBe("3");
    await userEvent.selectOptions(screen.getByLabelText("Sheet"), "Notes");
    expect(onChange).toHaveBeenLastCalledWith("sheet", "Notes");
    cleanup();

    // A header row that has not been found yet shows no number rather than a wrong one.
    show({ sheet: "Empty", has_header: true, header_row: null }, { sheet: ["Empty"] });
    expect((screen.getByLabelText("Header row (row number)") as HTMLInputElement).value).toBe("");
    cleanup();

    onChange = show({ encoding: "utf-8", unit: "line" }, { unit: ["line", "paragraph"], encoding: ["utf-8"] });
    await userEvent.selectOptions(screen.getByLabelText("One record per"), "paragraph");
    expect(onChange).toHaveBeenLastCalledWith("unit", "paragraph");
    cleanup();

    onChange = show({ format: "mbox" }, { format: ["eml", "mbox"] });
    await userEvent.selectOptions(screen.getByLabelText("The file holds"), "One message");
    expect(onChange).toHaveBeenLastCalledWith("format", "eml");
    cleanup();

    onChange = show({ encoding: "utf-8", has_header: true }, { encoding: ["utf-8"] });
    expect(screen.queryByLabelText(/Header row/)).toBeNull();
    await userEvent.click(screen.getByLabelText("The first row of a table names its columns"));
    expect(onChange).toHaveBeenLastCalledWith("has_header", false);
  });

  it("asks for a record path in JSON and a record element in XML", async () => {
    let onChange = show({ record_path: "/export/messages/message" }, { record_path: ["/export/messages/message", "/export/x"] });
    expect(screen.queryByLabelText("Structure")).toBeNull();
    const element = screen.getByLabelText("Record element") as HTMLInputElement;
    expect(element.value).toBe("/export/messages/message");
    expect(screen.getByText(/The element that is one record/).textContent).toContain("/export/x");
    await userEvent.clear(element);
    await userEvent.type(element, "/export/x{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("record_path", "/export/x");
    cleanup();

    onChange = show({ encoding: "utf-8", mode: "document", record_path: "" }, { record_path: ["", "items"] });
    expect(screen.getByLabelText("Record path")).toBeTruthy();
    expect(screen.getByText(/Where the array of records sits/).textContent).toContain("(top level), items");
    await userEvent.selectOptions(screen.getByLabelText("Structure"), "jsonl");
    expect(onChange).toHaveBeenLastCalledWith("mode", "jsonl");
    cleanup();

    show({ encoding: "utf-8", mode: "jsonl", record_path: "" });
    expect(screen.queryByLabelText("Record path")).toBeNull();
  });

  it("lets the importer find the header row again when another sheet is chosen", () => {
    expect(changedOptions({ sheet: "Calls", has_header: true, header_row: 4 }, "sheet", "Notes")).toEqual({
      sheet: "Notes",
      has_header: true,
    });
    expect(changedOptions({ sheet: "Calls", header_row: 4 }, "has_header", false)).toEqual({
      sheet: "Calls",
      header_row: 4,
      has_header: false,
    });
    expect(changedOptions({ table: "a" }, "table", "b")).toEqual({ table: "b" });
  });
});
