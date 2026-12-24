// Preparing cases through the API, for tests whose subject is something else, and reading
// what the server stored.
import { expect, type APIRequestContext, type APIResponse } from "@playwright/test";

export interface Mapping {
  artifact_type?: string;
  timestamp_field?: string;
  actor_field?: string;
  recipients_field?: string;
  title_field?: string | null;
  original_id_field?: string;
  timestamps?: Record<string, string>;
}

/** The roles of the fields of the generated messages.csv. */
export const MESSAGES: Mapping = {
  artifact_type: "chat message",
  timestamp_field: "Timestamp",
  title_field: null,
  actor_field: "From",
  recipients_field: "To",
  original_id_field: "Message ID",
  timestamps: { timezone: "America/New_York" },
};

export interface Case {
  uuid: string;
  /** As the list of cases at the top of every page shows it. */
  label: string;
  number: string;
}

let made = 0;

export class Workbench {
  constructor(private readonly request: APIRequestContext) {}

  private async read<T>(response: APIResponse): Promise<T> {
    expect(response.ok(), `${response.url()}: ${response.status()} ${await response.text()}`).toBe(true);
    return (await response.json()) as T;
  }

  async get<T>(path: string): Promise<T> {
    return this.read<T>(await this.request.get(path));
  }

  async post<T>(path: string, data?: unknown): Promise<T> {
    return this.read<T>(await this.request.post(path, data === undefined ? {} : { data }));
  }

  async put<T>(path: string, data: unknown): Promise<T> {
    return this.read<T>(await this.request.put(path, { data }));
  }

  /** A case of its own for one test, under a number that no other test has. */
  async newCase(name: string): Promise<Case> {
    made += 1;
    const number = `E2E-${process.env.TEST_WORKER_INDEX ?? "0"}-${made}`;
    const { case_uuid: uuid } = await this.post<{ case_uuid: string }>("/api/cases", {
      case_number: number,
      name,
      description: "Synthetic data for a browser test. Not evidence.",
    });
    return { uuid, number, label: `${number} — ${name}` };
  }

  /** Import a file as the wizard does (suggested mapping, then `mapping` over it) and wait
   *  until its records are stored. Returns how many there are. */
  async importFile(inCase: Case, name: string, content: Buffer, mapping: Mapping = {}): Promise<number> {
    const base = `/api/cases/${inCase.uuid}`;
    const source = await this.read<{ id: number }>(
      await this.request.post(`${base}/sources/upload?filename=${encodeURIComponent(name)}`, {
        data: content,
        headers: { "Content-Type": "application/octet-stream" },
      }),
    );
    const preview = await this.post<{ importer: { name: string }; options: unknown; suggested_mapping: object }>(
      `${base}/sources/${source.id}/preview`,
      { options: {} },
    );
    await this.post(`${base}/sources/${source.id}/ingest`, {
      importer: preview.importer.name,
      options: preview.options,
      mapping: { ...preview.suggested_mapping, ...mapping },
      name,
    });
    await this.jobsDone(inCase);
    const { datasets } = await this.get<{ datasets: { name: string; status: string; record_count: number }[] }>(
      `${base}/datasets`,
    );
    const dataset = datasets.find((one) => one.name === name);
    expect(dataset?.status).toBe("complete");
    return dataset?.record_count ?? 0;
  }

  async jobsDone(inCase: Case): Promise<void> {
    await expect
      .poll(
        async () => {
          const { jobs } = await this.get<{ jobs: { status: string }[] }>(`/api/cases/${inCase.uuid}/jobs`);
          return jobs.filter((job) => job.status === "queued" || job.status === "running").length;
        },
        { message: "jobs still running", timeout: 120_000 },
      )
      .toBe(0);
  }
}
