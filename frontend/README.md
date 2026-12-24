# ForAI Workbench — frontend

React + TypeScript single-page UI, built with Vite. The backend serves the built files
from `frontend/dist`; nothing is loaded from a CDN or any other host at runtime.

    npm ci            # install from package-lock.json (works from an offline npm cache)
    npm run dev       # dev server on 127.0.0.1:5173, /api proxied to 127.0.0.1:8765
    npm run typecheck # tsc --noEmit (strict), for src/ and for e2e/
    npm test          # vitest, single run
    npm run build     # type-check, then write frontend/dist
    npm run e2e       # browser tests against frontend/dist: run `npm run build` first

Runtime dependencies: `react`, `react-dom`, `@tanstack/react-virtual`. No router, CSS
framework, icon package or web font: routing is a small hash router (`src/lib/router.ts`),
icons are inline SVG (`src/components/Icon.tsx`), fonts are the system stack.

Rules that the code keeps to:

- Evidence text and model output are rendered as plain text only. No
  `dangerouslySetInnerHTML`, no Markdown, no auto-linked URLs, no images from content.
- `index.html` has no inline script (the server sends `script-src 'self'`).
- Citation validity comes from the server (`validation.segments`); the UI only displays it.
- Coverage statements and warnings from search and retrieval are always shown.

The browser tests (`e2e/`, Playwright) start the real server themselves (`e2e/server.py`),
with synthetic data, the scripted model and a temporary data directory that is removed
afterwards. They need the backend's dependencies: `backend/.venv`, or the Python named in
`FORAI_E2E_PYTHON`. The browser is not installed by `npm ci`; on a development machine with
network access, `npx playwright install chromium` fetches it once. It is a test tool:
nothing of it is in `dist`.

Layout: `src/api` (client, stream parser, wire types), `src/lib` (router, scope builder,
snippet and citation helpers, shortcuts, theme), `src/components` (shared widgets, source
record viewer, import wizard, answer renderer), `src/pages` (one file per screen),
`src/state/app.tsx` (status polling, open case, pins, theme), `src/test`.
