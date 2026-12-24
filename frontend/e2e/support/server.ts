// Starting and stopping the workbench (e2e/server.py) as a child process, the same way on
// Windows and on Linux: it says where it listens in one line, and it ends - and removes
// what it wrote - when its standard input is closed.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

export type ServerKind = "seeded" | "empty" | "accounts";

export interface Server {
  url: string;
  /** Address of the scripted model, as an examiner would type it in Settings. */
  model: string;
  /** Folder with the generated synthetic files. */
  samples: string;
  /** How many records each of them holds, counted by the generator while it wrote them. */
  records: Record<string, number>;
  /** Folder that holds everything this server wrote; gone after the server ended. */
  root: string;
}

export interface Running {
  server: Server;
  stop: () => Promise<void>;
}

const E2E = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const START_MS = 240_000;
const STOP_MS = 60_000;

/** FORAI_E2E_PYTHON, or the repository's own environment, or the machine's Python (where
 *  the checks install the dependencies). */
function python(): string {
  if (process.env.FORAI_E2E_PYTHON) return process.env.FORAI_E2E_PYTHON;
  const windows = process.platform === "win32";
  const venv = path.join(E2E, "..", "..", "backend", ".venv", ...(windows ? ["Scripts", "python.exe"] : ["bin", "python"]));
  if (existsSync(venv)) return venv;
  return windows ? "python" : "python3";
}

export async function startServer(kind: ServerKind): Promise<Running> {
  const child = spawn(python(), [path.join(E2E, "server.py"), kind], {
    cwd: E2E,
    stdio: ["pipe", "pipe", "inherit"],
    env: { ...process.env, PYTHONUTF8: "1" },
    windowsHide: true,
  });
  const ended = new Promise<string>((resolve) => {
    child.once("error", (error) => resolve(`could not be started: ${error.message}`));
    child.once("exit", (code, signal) => resolve(`ended with ${signal ?? `exit code ${code}`}`));
  });
  // (Writing to a process that has ended is an error event here, and no news.)
  child.stdin.on("error", () => undefined);

  let timer: NodeJS.Timeout | undefined;
  const said = new Promise<string>((resolve) => createInterface({ input: child.stdout }).once("line", resolve));
  const line = await Promise.race([
    said,
    ended.then((how) => Promise.reject(new Error(`The workbench for the browser tests (${kind}) ${how}; see above.`))),
    new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        child.kill();
        reject(new Error(`The workbench for the browser tests (${kind}) did not start within ${START_MS / 1000} s.`));
      }, START_MS);
    }),
  ]).finally(() => clearTimeout(timer));

  const stop = async () => {
    child.stdin.end();
    let late: NodeJS.Timeout | undefined;
    const how = await Promise.race([
      ended,
      new Promise<string>((resolve) => {
        late = setTimeout(() => {
          child.kill();
          resolve(`did not end within ${STOP_MS / 1000} s`);
        }, STOP_MS);
      }),
    ]).finally(() => clearTimeout(late));
    const { root } = JSON.parse(line) as Server;
    if (how !== "ended with exit code 0") throw new Error(`The workbench for the browser tests (${kind}) ${how}.`);
    if (existsSync(root)) throw new Error(`The browser tests left ${root} behind.`);
  };
  return { server: JSON.parse(line) as Server, stop };
}
