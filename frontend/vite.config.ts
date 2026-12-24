/// <reference types="vitest" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The backend serves the built files from frontend/dist with an SPA fallback.
// Nothing here references a CDN or any external host.
export default defineConfig({
  base: "./",
  // Compiled JSX goes through src/shown, which writes out characters that cannot be seen
  // in every text that reaches the page (src/shown/shown.ts).
  plugins: [react({ jsxImportSource: "@shown" })],
  // (A path from the project's root, which Vite resolves on every platform.)
  resolve: { alias: [{ find: /^@shown\//, replacement: "/src/shown/" }] },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8765", changeOrigin: false } },
  },
  build: { outDir: "dist", sourcemap: false, target: "es2020" },
  test: {
    environment: "jsdom",
    // The browser tests in e2e/ are run by Playwright (npm run e2e), not here.
    include: ["src/**/*.test.{ts,tsx}"],
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
