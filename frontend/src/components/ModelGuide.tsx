import type { InferenceSettings, ModelInfo } from "../api/types";
import { formatBytes } from "../lib/format";

/** The three places a model is chosen in, by the labels of the fields of the page. */
export type AskedOf = "Chat model" | "Model for pictures" | "Embedding model";

export interface Work {
  work: string;
  page: string;
  asked: AskedOf;
  needs: string;
}

/** What each kind of work asks of a model. No model is named here: which one is best
 * depends on the languages and the material of a case and on the machine, and nothing in
 * the workbench measures it. Models that were looked at are named, with the date, in
 * docs/MODELS.md. Every sentence below says what the server does: change it with the
 * code it describes. */
export const WORK: Work[] = [
  {
    work: "Questions about the case",
    page: "AI Analysis",
    asked: "Chat model",
    needs:
      "Answers only from the passages it is given and names them by their labels. The passages, the question and the earlier turns have to fit into the context window.",
  },
  {
    work: "Translations",
    page: "Translation",
    asked: "Chat model",
    needs:
      "Knows the languages of the case: no check of the workbench tells a wrong translation from a right one. Replies in a fixed structure, one entry for each text.",
  },
  {
    work: "Ratings",
    page: "Triage",
    asked: "Chat model",
    needs:
      "Many short requests, so speed counts. Replies in a fixed structure and quotes the record; the quotation is looked for in it.",
  },
  {
    work: "Names",
    page: "Entities",
    asked: "Chat model",
    needs:
      "Replies in a fixed structure and copies a name as it stands: a name is kept only where exactly that text is in the record.",
  },
  {
    work: "Summaries of conversations",
    page: "Communications",
    asked: "Chat model",
    needs:
      "Reads as many messages as fit into the context window, and names for each statement the messages it rests on.",
  },
  {
    work: "Summaries and contradictions",
    page: "Documents",
    asked: "Chat model",
    needs:
      "The longest requests: as many records of a document as fit into the context window, at most 200. Quotations are looked for in the records.",
  },
  {
    work: "Descriptions of pictures",
    page: "Pictures",
    asked: "Model for pictures",
    needs: "Takes pictures, by what the server reports. Nothing checks a description against the picture.",
  },
  {
    work: "Semantic and hybrid search",
    page: "Search",
    asked: "Embedding model",
    needs:
      "Knows the languages of the case, where a question in one language is to find records in another. Takes a whole passage, up to 1,200 characters: a longer one is found by its beginning only.",
  },
];

/** What a server's word for a capability means for the three choices; the others (tools,
 * audio) are of no use here: a model is given no tools and no recording. */
const CAN: [string, string][] = [
  ["completion", "chat"],
  ["vision", "pictures"],
  ["embedding", "embeddings"],
  ["thinking", "reasoning"],
];

export function canDo(model: ModelInfo): string {
  const said = CAN.filter(([word]) => model.capabilities.includes(word)).map(([, shown]) => shown);
  return said.length ? said.join(", ") : "not reported";
}

/** An embedding model that takes this many tokens or fewer shortens passages. */
export const SHORT_INPUT = 512;

/** What the chosen models and the settings do not agree on, from what the server reports. */
export function remarks(
  form: Pick<InferenceSettings, "chat_model" | "embedding_model" | "num_ctx" | "think">,
  models: ModelInfo[],
): string[] {
  const said: string[] = [];
  const chat = models.find((model) => model.name === form.chat_model);
  if (chat && chat.context_length !== null && chat.context_length < form.num_ctx) {
    said.push(
      `The context window is set to ${form.num_ctx.toLocaleString("en-US")} tokens and ${chat.name} was built with ` +
        `${chat.context_length.toLocaleString("en-US")}: the smaller figure is used.`,
    );
  }
  if (chat && chat.capabilities.includes("thinking") && form.think !== false) {
    said.push(
      `${chat.name} can reason before it answers, and reasoning is not switched off. What a model reasons counts ` +
        "against the longest reply. A reply that reaches it is cut off, and one with a fixed structure is then not used.",
    );
  }
  const embedding = models.find((model) => model.name === form.embedding_model);
  if (embedding && embedding.context_length !== null && embedding.context_length <= SHORT_INPUT) {
    said.push(
      `${embedding.name} takes ${embedding.context_length.toLocaleString("en-US")} tokens at once. ` +
        "A passage is up to 1,200 characters: the ones it refuses as too long are found by their beginning only, and the index says how many.",
    );
  }
  return said;
}

export function ModelGuide({
  form,
  models,
}: {
  form: Pick<InferenceSettings, "chat_model" | "embedding_model" | "num_ctx" | "think">;
  models: ModelInfo[] | null;
}) {
  const local = (models ?? []).filter((model) => !model.remote);
  const notes = remarks(form, local);
  return (
    <details className="model-guide">
      <summary>Which model for which work</summary>
      <p>
        The workbench cannot say which model is best. That depends on the languages and the material of a case and on
        this machine, and nothing here measures it. What it can say is what each kind of work asks of a model, and
        what the server reports about the models it has.
      </p>
      <div className="table-scroll">
        <table className="plain" aria-label="What each kind of work asks of a model">
          <thead>
            <tr>
              <th>Work</th>
              <th>Page</th>
              <th>Model</th>
              <th>What it asks of the model</th>
            </tr>
          </thead>
          <tbody>
            {WORK.map((row) => (
              <tr key={row.work}>
                <td>{row.work}</td>
                <td>{row.page}</td>
                <td>{row.asked}</td>
                <td>{row.needs}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul>
        <li>
          One chat model does the work of six pages. Where another one suits one kind of work better, choose it here
          before that work and the first one again after it: every result records the model that wrote it.
        </li>
        <li>
          A larger model is not the better choice on a machine that cannot hold it. What does not fit into the memory
          of the graphics card runs on the processor, and much slower.
        </li>
        <li>
          Try a model on made-up data before it is used on a case, and read what it wrote beside the records. The file
          MODELS.md in the folder docs names models that were looked at, when, and what was tried with them.
        </li>
      </ul>
      {models === null ? (
        <p className="faint">Test the connection or refresh the model list to see what the server reports.</p>
      ) : local.length === 0 ? (
        <p className="faint">The server reports no model of its own.</p>
      ) : (
        <div className="table-scroll">
          <table className="plain" aria-label="What the server reports about its models">
            <thead>
              <tr>
                <th>Model on this server</th>
                <th>Parameters</th>
                <th className="num">File</th>
                <th className="num">Tokens at once</th>
                <th>Reported as able to</th>
              </tr>
            </thead>
            <tbody>
              {local.map((model) => (
                <tr key={model.name}>
                  <td className="mono">{model.name}</td>
                  <td>{[model.parameter_size, model.quantization].filter(Boolean).join(", ") || "not reported"}</td>
                  <td className="num">{model.size ? formatBytes(model.size) : "not reported"}</td>
                  <td className="num">
                    {model.context_length !== null ? model.context_length.toLocaleString("en-US") : "not reported"}
                  </td>
                  <td>{canDo(model)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {notes.map((note) => (
        <p key={note} className="model-guide-note">
          {note}
        </p>
      ))}
    </details>
  );
}
