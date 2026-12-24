// The options of an importer, as controls. Which controls are shown follows from the
// options the importer answered with, so an importer that has no encoding or delimiter
// to choose shows none.

const DELIMITER_LABEL: Record<string, string> = {
  ",": "comma ( , )",
  "\t": "tab",
  ";": "semicolon ( ; )",
  "|": "pipe ( | )",
};
const UNIT_LABEL: Record<string, string> = {
  line: "Line",
  paragraph: "Paragraph (lines up to an empty line)",
};
const FORMAT_LABEL: Record<string, string> = {
  eml: "One message",
  mbox: "Mailbox of messages (mbox)",
};

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => String(item)) : [];
}

function withCurrent(current: string, offered: string[]): string[] {
  return [...new Set([current, ...offered])];
}

/** The options after one was changed. A header row found on one sheet says nothing about
 *  another, so choosing a sheet lets the importer look for it again. */
export function changedOptions(
  options: Record<string, unknown>,
  key: string,
  value: unknown,
): Record<string, unknown> {
  const next = { ...options, [key]: value };
  if (key === "sheet") delete next.header_row;
  return next;
}

interface Props {
  options: Record<string, unknown>;
  choices: Record<string, unknown>;
  onChange: (key: string, value: unknown) => void;
}

export function ImporterOptions({ options, choices, onChange }: Props) {
  const has = (key: string) => key in options;
  const recordPaths = strings(choices.record_path);
  const isJson = has("mode");
  // The importers count the header from 0 (rows above it); a person counts rows from 1.
  const headerRow = typeof options.header_row === "number" ? options.header_row + 1 : "";

  const select = (key: string, label: string, offered: string[], labels: Record<string, string> = {}) => (
    <div className="field">
      <label htmlFor={`wiz-${key}`}>{label}</label>
      <select id={`wiz-${key}`} value={String(options[key] ?? "")} onChange={(e) => onChange(key, e.target.value)}>
        {withCurrent(String(options[key] ?? ""), offered).map((value) => (
          <option key={value} value={value}>
            {labels[value] ?? value}
          </option>
        ))}
      </select>
    </div>
  );

  return (
    <>
      {has("encoding") ? select("encoding", "Text encoding", strings(choices.encoding)) : null}
      {has("format") ? select("format", "The file holds", strings(choices.format), FORMAT_LABEL) : null}
      {has("unit") ? select("unit", "One record per", strings(choices.unit), UNIT_LABEL) : null}
      {has("table") ? select("table", "Table", strings(choices.table)) : null}
      {has("sheet") ? select("sheet", "Sheet", strings(choices.sheet)) : null}
      {has("delimiter")
        ? select(
            "delimiter",
            "Delimiter",
            strings(choices.delimiter).length ? strings(choices.delimiter) : [",", "\t", ";", "|"],
            DELIMITER_LABEL,
          )
        : null}
      {has("has_header") ? (
        <div className="field">
          {has("header_row") ? (
            <>
              <label htmlFor="wiz-header-row">
                {has("delimiter") ? "Header row (line number)" : "Header row (row number)"}
              </label>
              <input
                id="wiz-header-row"
                type="number"
                min={1}
                value={headerRow}
                disabled={options.has_header === false}
                onChange={(e) => {
                  const row = Math.floor(Number(e.target.value));
                  if (Number.isFinite(row) && row >= 1) onChange("header_row", row - 1);
                }}
              />
            </>
          ) : (
            <span className="label">Tables</span>
          )}
          <label className="check">
            <input
              type="checkbox"
              checked={options.has_header !== false}
              onChange={(e) => onChange("has_header", e.target.checked)}
            />
            {has("header_row") ? "File has a header row" : "The first row of a table names its columns"}
          </label>
        </div>
      ) : null}
      {isJson ? (
        <div className="field">
          <label htmlFor="wiz-mode">Structure</label>
          <select id="wiz-mode" value={String(options.mode ?? "document")} onChange={(e) => onChange("mode", e.target.value)}>
            {(strings(choices.mode).length ? strings(choices.mode) : ["document", "jsonl"]).map((mode) => (
              <option key={mode} value={mode}>
                {mode === "jsonl" ? "JSON Lines (one record per line)" : "Single JSON document"}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {has("record_path") && options.mode !== "jsonl" ? (
        <div className="field">
          <label htmlFor="wiz-record-path">{isJson ? "Record path" : "Record element"}</label>
          <input
            id="wiz-record-path"
            type="text"
            list="wiz-record-paths"
            defaultValue={String(options.record_path ?? "")}
            key={String(options.record_path ?? "")}
            onBlur={(e) => {
              if (e.target.value !== String(options.record_path ?? "")) onChange("record_path", e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") (e.target as HTMLInputElement).blur();
            }}
          />
          <datalist id="wiz-record-paths">
            {recordPaths.map((path) => (
              <option key={path} value={path} />
            ))}
          </datalist>
          <span className="hint">
            {isJson
              ? "Where the array of records sits in the document"
              : "The element that is one record, as a path from the top of the document"}
            {recordPaths.length ? ` — found: ${recordPaths.map((p) => p || "(top level)").join(", ")}` : ""}
          </span>
        </div>
      ) : null}
    </>
  );
}
