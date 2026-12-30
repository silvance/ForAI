// What a page says about the Ollama server on this machine that the workbench starts
// itself (start_ollama in the configuration file). The sentences are the server's; this
// only chooses what is shown where the server gave none, and what is marked.

export interface StartedHere {
  state: string;
  sentence: string;
}

export function startedHere(on: boolean | undefined, said: StartedHere | undefined): { text: string; warning: boolean } {
  if (!on) return { text: "off: the workbench starts no program", warning: false };
  if (!said || !said.sentence) {
    return {
      text: "on: where the endpoint is Ollama's on this machine and nothing answers there",
      warning: false,
    };
  }
  // A server that could not be started, or that ended by itself: the examiner has to do something.
  return { text: said.sentence, warning: said.state === "failed" || said.state === "ended" };
}
