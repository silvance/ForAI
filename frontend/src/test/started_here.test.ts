import { describe, expect, it } from "vitest";

import { startedHere } from "../lib/startedHere";

describe("what the page says about the Ollama server the workbench starts", () => {
  it("says that nothing is started where the configuration does not ask for it", () => {
    expect(startedHere(false, { state: "off", sentence: "" })).toEqual({
      text: "off: the workbench starts no program",
      warning: false,
    });
    // An earlier server, which says nothing of it.
    expect(startedHere(undefined, undefined).text).toContain("starts no program");
  });

  it("gives the server's sentence, and marks only what the examiner has to act on", () => {
    const started = "The workbench started Ollama 0.40.25 (C:/Ollama/ollama.exe) at 127.0.0.1:11434.";
    expect(startedHere(true, { state: "started", sentence: started })).toEqual({ text: started, warning: false });
    expect(startedHere(true, { state: "found", sentence: "A model server answered already." }).warning).toBe(false);
    expect(startedHere(true, { state: "not_here", sentence: "On another machine." }).warning).toBe(false);
    expect(startedHere(true, { state: "starting", sentence: "Starting." }).warning).toBe(false);
    for (const state of ["failed", "ended"]) {
      expect(startedHere(true, { state, sentence: "It ended (exit code 1)." })).toEqual({
        text: "It ended (exit code 1).",
        warning: true,
      });
    }
  });

  it("says what the switch does while the server has said nothing yet", () => {
    expect(startedHere(true, { state: "off", sentence: "" }).text).toContain("nothing answers there");
    expect(startedHere(true, undefined).warning).toBe(false);
  });
});
