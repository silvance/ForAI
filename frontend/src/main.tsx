import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { applyTheme, loadTheme } from "./lib/theme";
import { AppProvider } from "./state/app";
import { SessionGate } from "./state/session";
import "./styles.css";

// Theme is applied from the bundle (the CSP forbids inline scripts in index.html).
applyTheme(loadTheme());

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <SessionGate>
      <AppProvider>
        <App />
      </AppProvider>
    </SessionGate>
  </StrictMode>,
);
