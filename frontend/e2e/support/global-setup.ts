// The workbench with the demonstration case, once for the whole run.
import { startServer } from "./server.ts";

export const SEEDED = "FORAI_E2E_SEEDED_SERVER";

export default async function globalSetup(): Promise<() => Promise<void>> {
  const running = await startServer("seeded");
  process.env[SEEDED] = JSON.stringify(running.server);
  return running.stop;
}
