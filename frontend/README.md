# ForAI Workbench — frontend

React + TypeScript single-page UI, built with Vite. The backend serves the built files
from `frontend/dist`; nothing is loaded from a CDN or any other host at runtime.

    npm ci            # install from package-lock.json (works from an offline npm cache)
    npm run dev       # dev server on 127.0.0.1:5173, /api proxied to 127.0.0.1:8765
    npm run typecheck # tsc --noEmit (strict)
    npm test          # vitest, single run
    npm run build     # type-check, then write frontend/dist

Runtime dependencies: `react`, `react-dom`, `@tanstack/react-virtual`. No router, CSS
framework, icon package or web font: routing is a small hash router (`src/lib/router.ts`),
icons are inline SVG (`src/components/Icon.tsx`), fonts are the system stack.

Rules that the code keeps to:

- Evidence text and model output are rendered as plain text only. No
  `dangerouslySetInnerHTML`, no Markdown, no auto-linked URLs, no images from content.
- `index.html` has no inline script (the server sends `script-src 'self'`).
- Citation validity comes from the server (`validation.segments`); the UI only displays it.
- Coverage statements and warnings from search and retrieval are always shown.

Layout: `src/api` (client, stream parser, wire types), `src/lib` (router, scope builder,
snippet and citation helpers, shortcuts, theme), `src/components` (shared widgets, source
record viewer, import wizard, answer renderer), `src/pages` (one file per screen),
`src/state/app.tsx` (status polling, open case, pins, theme), `src/test`.
