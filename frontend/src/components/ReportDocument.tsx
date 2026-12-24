// A report as the server laid it out. Every value is shown as text: titles, statements
// and quotations come from the examiner and from evidence, and are never markup here.

import type { ReportBlock, ReportItemBlock, ReportSection } from "../api/types";

const AI_MARK = "AI-GENERATED";

/** A label with the mark for model output set off as a badge wherever it occurs. */
function Marked({ text }: { text: string }) {
  const parts = text.split(AI_MARK);
  return (
    <>
      {parts.map((part, index) => (
        <span key={index}>
          {index > 0 ? <span className="badge ai">AI-generated</span> : null}
          {part}
        </span>
      ))}
    </>
  );
}

function Item({ item }: { item: ReportItemBlock }) {
  return (
    <div className={`report-item${item.draft ? " draft" : ""}`}>
      <div className="report-item-head">
        <span className={`badge ${item.draft ? "warn" : ""}`}>{item.label}</span>
        {item.ai_assisted ? (
          <span
            className="badge ai"
            title={item.draft ? "Drafted from a model's answer; not approved by the examiner" : "Drafted from a model's answer, then saved by the examiner"}
          >
            AI-assisted
          </span>
        ) : null}
      </div>
      {item.title ? (
        <h4 dir="auto">{item.title}</h4>
      ) : null}
      <div className="report-text" dir="auto">
        {item.body}
      </div>
      <div className="muted small">{item.meta}</div>
      {item.references.length === 0 ? <div className="muted small">No supporting reference.</div> : null}
      {item.references.map((lines, index) => (
        <div className="kv report-ref" key={index}>
          {lines.map(([name, value], line) => (
            <div className="report-kv-row" key={line}>
              <div className="k">
                <Marked text={name} />
              </div>
              <div className="v report-text" dir="auto">
                {value}
              </div>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function Block({ block }: { block: ReportBlock }) {
  switch (block.type) {
    case "p":
      return (
        <p className="report-text" dir="auto">
          {block.text}
        </p>
      );
    case "label":
      return <div className="report-label">{block.text}</div>;
    case "kv":
      return (
        <div className="kv report-ref">
          {block.rows.map(([name, value], index) => (
            <div className="report-kv-row" key={index}>
              <div className="k">{name}</div>
              <div className="v report-text" dir="auto">
                {value}
              </div>
            </div>
          ))}
        </div>
      );
    case "table":
      return (
        <div className="table-scroll">
          <table className="plain report-table">
            <thead>
              <tr>
                {block.header.map((cell, index) => (
                  <th key={index}>{cell}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.length === 0 ? (
                <tr>
                  <td colSpan={block.header.length} className="muted">
                    None.
                  </td>
                </tr>
              ) : null}
              {block.rows.map((row, index) => (
                <tr key={index}>
                  {row.map((cell, column) => (
                    <td key={column} dir="auto">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    default:
      return <Item item={block} />;
  }
}

export function ReportDocument({ sections }: { sections: ReportSection[] }) {
  return (
    <div className="report-doc">
      {sections.map((section) => (
        <section key={section.heading} aria-label={section.heading}>
          <h3>{section.heading}</h3>
          {section.blocks.map((block, index) => (
            <Block block={block} key={index} />
          ))}
        </section>
      ))}
    </div>
  );
}
