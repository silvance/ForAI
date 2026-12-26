import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ModelInfo } from "../api/types";
import { canDo, ModelGuide, remarks, SHORT_INPUT, WORK } from "../components/ModelGuide";

function model(partial: Partial<ModelInfo> & { name: string }): ModelInfo {
  return {
    digest: "",
    size: 0,
    family: "",
    parameter_size: "",
    quantization: "",
    remote: false,
    capabilities: [],
    context_length: null,
    embedding_length: null,
    ...partial,
  };
}

const settings = { chat_model: "", embedding_model: "", num_ctx: 8192, think: null };

describe("which model for which work", () => {
  it("has a line for every kind of work, each with one of the three places a model is chosen in", () => {
    render(<ModelGuide form={settings} models={null} />);
    const table = screen.getByRole("table", { name: "What each kind of work asks of a model" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(WORK.length);
    expect(new Set(WORK.map((row) => row.asked))).toEqual(new Set(["Chat model", "Model for pictures", "Embedding model"]));
    for (const [at, row] of WORK.entries()) {
      const cells = within(rows[at]).getAllByRole("cell").map((cell) => cell.textContent);
      expect(cells).toEqual([row.work, row.page, row.asked, row.needs]);
    }
    expect(new Set(WORK.map((row) => row.work)).size).toBe(WORK.length);
  });

  it("says that it cannot name the best model, and asks for the list where the server was not asked", () => {
    render(<ModelGuide form={settings} models={null} />);
    expect(screen.getByText(/The workbench cannot say which model is best/)).toBeInTheDocument();
    expect(screen.getByText(/Test the connection or refresh the model list/)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "What the server reports about its models" })).toBeNull();
  });

  it("lists what the server reports of each of its own models, and nothing of a remote one", () => {
    const models = [
      model({ name: "one:9b", size: 6_600_000_000, parameter_size: "9.0B", quantization: "Q4_K_M", context_length: 262144,
              capabilities: ["completion", "vision", "tools", "thinking"] }),
      model({ name: "two-embed", context_length: 2048, embedding_length: 768, capabilities: ["embedding"] }),
      model({ name: "three" }),
      model({ name: "elsewhere:cloud", remote: true, capabilities: ["completion"] }),
    ];
    render(<ModelGuide form={settings} models={models} />);
    const rows = within(screen.getByRole("table", { name: "What the server reports about its models" })).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent))).toEqual([
      ["one:9b", "9.0B, Q4_K_M", "6.1 GB", "262,144", "chat, pictures, reasoning"],
      ["two-embed", "not reported", "not reported", "2,048", "embeddings"],
      ["three", "not reported", "not reported", "not reported", "not reported"],
    ]);
  });

  it("says so where the server reports no model of its own", () => {
    render(<ModelGuide form={settings} models={[model({ name: "elsewhere:cloud", remote: true })]} />);
    expect(screen.getByText("The server reports no model of its own.")).toBeInTheDocument();
  });

  it("names a capability by what it means here and leaves out the ones of no use", () => {
    expect(canDo(model({ name: "a", capabilities: ["tools", "audio"] }))).toBe("not reported");
    expect(canDo(model({ name: "a", capabilities: ["thinking", "embedding", "vision", "completion"] }))).toBe(
      "chat, pictures, embeddings, reasoning",
    );
  });
});

describe("what the chosen models and the settings do not agree on", () => {
  const chat = (context: number | null, capabilities = ["completion"]) =>
    model({ name: "chat:1", context_length: context, capabilities });

  it("says that the smaller context is used, from the first token the setting is larger by", () => {
    expect(remarks({ ...settings, chat_model: "chat:1", think: false }, [chat(8192)])).toEqual([]);
    expect(remarks({ ...settings, chat_model: "chat:1", think: false }, [chat(null)])).toEqual([]);
    const said = remarks({ ...settings, chat_model: "chat:1", think: false }, [chat(8191)]);
    expect(said).toHaveLength(1);
    expect(said[0]).toContain("set to 8,192 tokens and chat:1 was built with 8,191: the smaller figure is used");
  });

  it("says what reasoning costs unless it is switched off, and only of a model that has it", () => {
    const thinking = [chat(null, ["completion", "thinking"])];
    expect(remarks({ ...settings, chat_model: "chat:1", think: false }, thinking)).toEqual([]);
    expect(remarks({ ...settings, chat_model: "chat:1", think: null }, [chat(null)])).toEqual([]);
    for (const think of [null, true]) {
      const said = remarks({ ...settings, chat_model: "chat:1", think }, thinking);
      expect(said).toHaveLength(1);
      expect(said[0]).toContain("counts against the longest reply");
    }
  });

  it("says that an embedding model with a short input finds long passages by their beginning", () => {
    const embedding = (context: number | null) => [model({ name: "embed:1", context_length: context, capabilities: ["embedding"] })];
    expect(remarks({ ...settings, embedding_model: "embed:1" }, embedding(SHORT_INPUT + 1))).toEqual([]);
    expect(remarks({ ...settings, embedding_model: "embed:1" }, embedding(null))).toEqual([]);
    const said = remarks({ ...settings, embedding_model: "embed:1" }, embedding(SHORT_INPUT));
    expect(said).toHaveLength(1);
    expect(said[0]).toContain("embed:1 takes 512 tokens at once");
  });

  it("says nothing of a model that is not chosen or that the server does not list", () => {
    const models = [chat(1024, ["completion", "thinking"]), model({ name: "embed:1", context_length: 256 })];
    expect(remarks(settings, models)).toEqual([]);
    expect(remarks({ ...settings, chat_model: "other", embedding_model: "another" }, models)).toEqual([]);
  });

  it("shows the remarks under the tables", () => {
    render(<ModelGuide form={{ ...settings, chat_model: "chat:1" }} models={[chat(4096, ["completion", "thinking"])]} />);
    expect(screen.getByText(/was built with 4,096: the smaller figure is used/)).toBeInTheDocument();
    expect(screen.getByText(/can reason before it answers, and reasoning is not switched off/)).toBeInTheDocument();
  });
});
