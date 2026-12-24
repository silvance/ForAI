// Inline SVG icons (no icon package, no external assets). 16x16 viewBox, stroke-based.

const PATHS: Record<string, string> = {
  dashboard: "M2 2h5v6H2zM9 2h5v3H9zM9 7h5v7H9zM2 10h5v4H2z",
  cases: "M2 4.5h4l1.2 1.5H14v7.5H2z",
  evidence: "M3 2h7l3 3v9H3zM10 2v3h3M5.5 8h5M5.5 10.5h5",
  search: "M7 12A5 5 0 1 0 7 2a5 5 0 0 0 0 10zM10.6 10.6L14 14",
  analysis: "M2 3h12v8H7l-3 3v-3H2zM5 6h6M5 8.5h4",
  audit: "M8 1.5l5 2v4c0 3.2-2.1 5.6-5 7-2.9-1.4-5-3.8-5-7v-4zM5.8 8l1.6 1.6 3-3.2",
  settings:
    "M8 10.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 0 0 0 4.4zM8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4",
  warn: "M8 2l6.5 11.5h-13zM8 6.5v3.2M8 11.6v.4",
  info: "M8 14.5a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM8 7.2v4M8 4.8v.4",
  check: "M2.5 8.5l3.5 3.5 7.5-8",
  x: "M3.5 3.5l9 9M12.5 3.5l-9 9",
  pin: "M6 2h4l-.6 4.2 2.6 2.3H4l2.6-2.3zM8 8.5V14",
  upload: "M8 11V2.5M4.5 6L8 2.5 11.5 6M2.5 11v2.5h11V11",
  download: "M8 2.5V11M4.5 7.5L8 11l3.5-3.5M2.5 13.5h11",
  copy: "M5.5 5.5h8v8h-8zM2.5 10.5v-8h8",
  stop: "M4 4h8v8H4z",
  play: "M4.5 3l8 5-8 5z",
  plus: "M8 3v10M3 8h10",
  doc: "M4 1.5h5.5L12.5 4.5v10h-8.5zM9.5 1.5v3h3",
  robot: "M4 6h8v7H4zM8 6V3.5M8 3.2v.2M6.2 9v.6M9.8 9v.6M2.5 9v2M13.5 9v2",
  comms: "M2 2.5h8v5.5H6L4 10V8H2zM11.5 6H14v5.5h-1.5v2l-2-2H7V10",
  triage: "M2 3.5h12M2 8h8M2 12.5h4.5M12.5 7v6.5M10.5 11.5l2 2 2-2",
  translate: "M2 3.5h7M5.5 2v1.5M3 3.5c.5 2.5 2.5 4.5 5 5.5M8 3.5C7.5 6 5.5 8 2.5 9M8.5 14l2.75-7L14 14M9.5 11.8H13",
  user: "M8 8a2.8 2.8 0 1 0 0-5.6A2.8 2.8 0 0 0 8 8zM2.8 14c.5-2.6 2.6-4 5.2-4s4.7 1.4 5.2 4",
  sortAsc: "M8 3.5l3.5 4.5h-7z",
  sortDesc: "M8 12.5L4.5 8h7z",
  help: "M8 14.5a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM6.2 6.3a1.9 1.9 0 1 1 2.6 1.8c-.5.3-.8.7-.8 1.3M8 11.4v.3",
  refresh: "M13 8a5 5 0 1 1-1.5-3.6M13 2.5v3h-3",
  lock: "M4 7.5h8v6H4zM5.5 7.5V5.2a2.5 2.5 0 0 1 5 0v2.3",
  flag: "M3.5 14V2.5M3.5 3h8l-1.5 2.8L11.5 8.5h-8",
  dup: "M2.5 2.5h7v7h-7zM6.5 6.5h7v7h-7z",
  bookmark: "M4 2h8v12l-4-3-4 3z",
  pages: "M5.5 3.5h5L13 6v8.5H5.5zM10.5 3.5V6H13M3 12V1.5h6",
  picture: "M2 3h12v10H2zM2 11l3.5-3.5 2.5 2.5 2-2 4 4M10.5 6.2a.7.7 0 1 0 0-1.4.7.7 0 0 0 0 1.4",
  clock: "M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2zM8 4.5V8l2.5 1.5",
  note: "M2.5 2.5h11v8l-3 3h-8zM10.5 13.5v-3h3M5 5.5h6M5 8h4",
};

export function Icon({ name, title }: { name: string; title?: string }) {
  const d = PATHS[name] ?? PATHS.info;
  return (
    <svg
      className="icon"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      strokeLinecap="round"
      strokeLinejoin="round"
      role={title ? "img" : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      {title ? <title>{title}</title> : null}
      <path d={d} />
    </svg>
  );
}
