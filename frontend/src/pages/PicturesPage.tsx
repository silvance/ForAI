// Pictures: every picture record of the case, with what a model wrote about it where one
// was asked. The list is of records, whatever a model said or did not say; the filter
// over descriptions says that it looks at a model's words and how many pictures have none.

import { useCallback, useEffect, useRef, useState } from "react";

import { get, post } from "../api/client";
import type { Dataset, Job, PictureItem, PictureList } from "../api/types";
import { Empty, ErrorNote, Modal, Note, ProgressBar } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { NOT_A_TRANSCRIPTION } from "../components/PictureView";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatBytes, formatCount, formatUtc } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { useApp } from "../state/app";

const PAGE = 100;
type Described = "all" | "yes" | "no";

function running(job: Job): boolean {
  return job.status === "queued" || job.status === "running";
}

export function PicturesPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notifyError, status } = useApp();
  const datasets = useLoad(() => get<{ datasets: Dataset[] }>(`${base}/datasets`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[] }>(`${base}/jobs`), [caseUuid]);
  const datasetId = Number(params.d) || 0;
  const selected = Number(params.r) || null;
  const go = (changes: Record<string, string | number | undefined>) =>
    navigate("/pictures", { d: datasetId || undefined, r: selected ?? undefined, ...changes });

  const [described, setDescribed] = useState<Described>("all");
  const [draft, setDraft] = useState("");
  const [text, setText] = useState("");
  const [list, setList] = useState<PictureList | null>(null);
  const [items, setItems] = useState<PictureItem[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [asking, setAsking] = useState(false);
  const [maxPictures, setMaxPictures] = useState("200");
  const [refresh, setRefresh] = useState(0);
  const request = useRef(0);

  const load = useCallback(
    async (afterId: number) => {
      const mine = ++request.current;
      try {
        const page = await post<PictureList>(`${base}/pictures/list`, {
          dataset_id: datasetId || null,
          described: described === "all" ? null : described === "yes",
          text,
          after_id: afterId,
          limit: PAGE,
        });
        if (mine !== request.current) return;
        setError(null);
        setList(page);
        setItems((current) => (afterId ? [...current, ...page.items] : page.items));
      } catch (err) {
        if (mine === request.current) setError(err);
      }
    },
    [base, datasetId, described, text],
  );
  useEffect(() => {
    void load(0);
  }, [load]);

  // The job of this page: pictures of the chosen dataset (or of the case) given to the model.
  const mine = (jobs.data?.jobs ?? []).filter(
    (job) => job.kind === "picture_descriptions" && !job.params.artifact_id && (Number(job.params.dataset_id) || 0) === datasetId,
  );
  const active = mine.filter(running);
  const lastJob = mine[0] ?? null;
  const wasBusy = useRef(0);
  useInterval(() => void jobs.reload(), 1000, active.length > 0);
  useEffect(() => {
    if (wasBusy.current > 0 || active.length > 0) {
      void load(0);
      setRefresh((n) => n + 1);
    }
    wasBusy.current = active.length;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active.length, active[0]?.progress_current]);

  const limit = Number(maxPictures);
  const limitValid = Number.isInteger(limit) && limit >= 1 && limit <= 5000;
  const start = async () => {
    try {
      await post(`${base}/pictures/describe`, { dataset_id: datasetId || null, max_pictures: limit });
      setAsking(false);
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  const pictureSets = (datasets.data?.datasets ?? []).filter((d) => d.importer === "image_files" && !d.withdrawn);
  const visionModel = status?.inference.vision_model ?? "";
  const without = list ? list.total - list.with_description : 0;

  const columns: Column<PictureItem>[] = [
    { key: "ref", header: "Record", width: "84px", className: "mono", render: (r) => r.ref },
    {
      key: "file",
      header: "File",
      width: "minmax(150px, 1fr)",
      render: (r) => (
        <>
          {r.flagged ? (
            <span title="Text values of this file read like an instruction to an AI system">
              <Icon name="flag" />{" "}
            </span>
          ) : null}
          {r.file_name}
        </>
      ),
    },
    {
      key: "kind",
      header: "Format, size",
      width: "150px",
      render: (r) => `${(r.format ?? "?").toUpperCase()} ${r.width ?? "?"}×${r.height ?? "?"} · ${formatBytes(r.bytes)}`,
    },
    { key: "time", header: "Time (UTC)", width: "128px", className: "mono", render: (r) => formatUtc(r.ts_utc) },
    {
      key: "description",
      header: "A model's description",
      width: "minmax(220px, 2fr)",
      render: (r) =>
        r.description ? (
          <span title={r.description.text}>
            <span className={`badge ${r.description.review.status === "confirmed" ? "confirmed" : "ai"}`}>
              <Icon name="robot" /> {r.description.review.status === "unreviewed" ? "model" : r.description.review.status}
            </span>{" "}
            {r.description.text.slice(0, 160)}
          </span>
        ) : r.not_given ? (
          <span className="faint">not given to a model</span>
        ) : (
          <span className="muted">none</span>
        ),
    },
  ];

  const controls = (
    <>
      <div className="pane-head">
        <h2>Pictures</h2>
      </div>
      <div className="pane-body">
        <div className="filter-group trn-choose">
          <h3>Which pictures</h3>
          <label htmlFor="pic-dataset">Dataset</label>
          <select id="pic-dataset" value={datasetId || ""} onChange={(e) => go({ d: Number(e.target.value) || undefined, r: undefined })}>
            <option value="">All datasets of pictures</option>
            {pictureSets.map((dataset) => (
              <option key={dataset.id} value={dataset.id}>
                {dataset.name} ({formatCount(dataset.record_count)})
              </option>
            ))}
          </select>
          <label htmlFor="pic-described">Description by a model</label>
          <select id="pic-described" value={described} onChange={(e) => setDescribed(e.target.value as Described)}>
            <option value="all">with or without</option>
            <option value="yes">with one</option>
            <option value="no">without one</option>
          </select>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              setText(draft.trim());
            }}
          >
            <label className="sr-only" htmlFor="pic-text">
              Words in a model's description
            </label>
            <input
              id="pic-text"
              type="text"
              placeholder="Words in a model's description"
              value={draft}
              maxLength={200}
              onChange={(e) => setDraft(e.target.value)}
              style={{ flex: 1, minWidth: 0 }}
            />
            <button className="btn small" type="submit" disabled={draft.trim() === text}>
              Filter
            </button>
          </form>
          <div className="faint">
            This filter reads what a model wrote, not the pictures. To search what the files say about themselves (names,
            dates, camera, text values), use Search.
          </div>
        </div>
        <div className="filter-group">
          <h3>Descriptions by a model</h3>
          {visionModel ? (
            <div className="muted">
              Model for pictures: <span className="mono">{visionModel}</span>
            </div>
          ) : (
            <Note kind="info">No model for pictures is chosen. Choose one in Settings to have pictures described.</Note>
          )}
          {active.length > 0 ? (
            <div className="stack">
              <ProgressBar current={active[0].progress_current} total={active[0].progress_total} />
              <button className="btn small" onClick={() => void post(`${base}/jobs/${active[0].id}/cancel`).then(() => jobs.reload())}>
                <Icon name="stop" /> Stop
              </button>
            </div>
          ) : (
            <button className="btn small" disabled={readOnly || !visionModel || !list || without === 0} onClick={() => setAsking(true)}>
              <Icon name="robot" /> Describe pictures with the model…
            </button>
          )}
          {active.length === 0 && lastJob && lastJob.status !== "complete" ? (
            <Note kind={lastJob.status === "failed" ? "error" : "warn"}>
              Last job {lastJob.status}: {lastJob.error || lastJob.message || "it can be started again and goes on with the pictures that have no description."}
            </Note>
          ) : active.length === 0 && lastJob && lastJob.message ? (
            <div className="muted">Last job: {lastJob.message}</div>
          ) : null}
          <div className="faint">{NOT_A_TRANSCRIPTION}</div>
        </div>
      </div>
    </>
  );

  const listPane = (
    <>
      <div className="pane-head">
        <h2>Picture records</h2>
        {list ? <span className="muted">{formatCount(list.matching)} listed</span> : null}
      </div>
      <ErrorNote error={error} />
      {list ? (
        <div className="coverage" role="status">
          {list.coverage_statement}
        </div>
      ) : null}
      <VirtualTable
        rows={items}
        columns={columns}
        rowKey={(r) => r.artifact_id}
        ariaLabel="Picture records"
        selectedKey={selected ?? undefined}
        onSelect={(r) => go({ r: r.artifact_id })}
        onEndReached={() => {
          if (list?.next_after_id) void load(list.next_after_id);
        }}
        keyboard
        empty={
          <Empty title={list && list.total === 0 ? "No picture records" : "No picture matches"}>
            {list && list.total === 0
              ? "Import a picture file, or a ZIP archive of pictures, on the Evidence page."
              : "Change the filter. A picture without a description cannot match words in one."}
          </Empty>
        }
      />
    </>
  );

  const viewerPane = (
    <>
      <div className="pane-head">
        <h2>Record</h2>
      </div>
      <div className="pane-body flush">
        <SourceViewer caseUuid={caseUuid} artifactId={selected} pictureRefresh={refresh} onPictureChanged={() => void load(0)} />
      </div>
    </>
  );

  const compact = window.innerWidth < 1700;
  return (
    <>
      <Panes
        storageKey="pictures"
        panes={[
          { id: "filters", label: "Pictures", width: compact ? 260 : 290, min: 220, max: 480, content: controls },
          { id: "list", label: "Picture records", content: listPane },
          { id: "viewer", label: "Record", width: compact ? 500 : 600, min: 340, max: 1100, content: viewerPane },
        ]}
      />
      {asking && list ? (
        <Modal
          title="Describe pictures with the model"
          onClose={() => setAsking(false)}
          footer={
            <>
              <button className="btn" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button className="btn primary" disabled={!limitValid} onClick={() => void start()}>
                Start
              </button>
            </>
          }
        >
          <div className="stack">
            <p>
              The model for pictures (<span className="mono">{visionModel}</span>) is given the pictures {datasetId ? "of this dataset" : "of the case"}{" "}
              that have no description, one picture in one request, in order of record number. It is given the picture and nothing
              else of the case. Every request is recorded as an AI run. {formatCount(without)} of {formatCount(list.total)} picture(s) have no
              description.
            </p>
            <label htmlFor="pic-max">Give at most this many pictures now (1 to 5,000)</label>
            <input id="pic-max" type="number" min={1} max={5000} value={maxPictures} onChange={(e) => setMaxPictures(e.target.value)} />
            <div className="muted">
              A description is a model's text: it may be wrong, incomplete or invented, and words in a picture can mislead a
              model. It is marked as a model's and stays unreviewed until you decide. Pictures in a format or of a size that is
              not given to a model are counted and left out.
            </div>
          </div>
        </Modal>
      ) : null}
    </>
  );
}
