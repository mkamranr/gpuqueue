import { useState } from "react";
import { useAction, usePolled, useRights } from "./api";
import {
  canCancel,
  canPause,
  canResume,
  canRetry,
  commandLine,
  describeEvent,
  duration,
  gigabytes,
  gpuList,
  gpuNames,
  hasEnded,
  jobTitle,
  moment,
  secondsBetween,
} from "./format";
import { LogViewer } from "./LogViewer";
import { Pending, Progress, Status, useTicking } from "./parts";
import type { EventListResponse, GPUListResponse, JobResponse } from "./types";

export function JobPage({ id }: { id: string }) {
  const path = `/jobs/${encodeURIComponent(id)}`;
  const [settled, setSettled] = useState(false);
  const interval = settled ? 10_000 : 2000;
  const job = usePolled<JobResponse>(path, interval);
  const events = usePolled<EventListResponse>(`${path}/events?limit=500`, interval);
  const gpus = usePolled<GPUListResponse>("/gpus", null);
  const action = useAction();
  const rights = useRights();
  const [confirming, setConfirming] = useState(false);
  const now = useTicking(["RUNNING", "PAUSING"].includes(job.data?.status ?? ""));

  if (job.data && hasEnded(job.data.status) !== settled) setSettled(!settled);
  if (!job.data) {
    return job.error?.status === 404 ? (
      <p className="empty">
        There is no job with this ID. <a href="#/jobs">See all jobs</a>
      </p>
    ) : (
      <Pending error={job.error} />
    );
  }
  const { data } = job;
  const mayChange = rights.job(data.submitted_by);
  const attempt = data.latest_attempt;
  const names = gpuNames(gpus.data?.items ?? []);

  async function send(change: "cancel" | "retry" | "pause" | "resume") {
    setConfirming(false);
    if (await action.run(`${path}/${change}`)) {
      job.refresh();
      events.refresh();
    }
  }

  const { gpu, gpu_count, exclusive, placement, worker } = data.resources;
  const settings = [
    worker === "any" ? "on any machine" : worker && worker !== "local" && `on ${worker}`,
    exclusive && "alone",
    placement !== "any" && `placement: ${placement}`,
  ]
    .filter(Boolean)
    .join(", ");
  const wanted =
    gpu === "auto"
      ? gpu_count > 1
        ? "any GPUs"
        : "any GPU"
      : (Array.isArray(gpu) ? gpu : [gpu])
          .map((item) => (typeof item === "number" ? `GPU ${item}` : (names.get(item) ?? item)))
          .join(" or ");
  const each = gpu_count > 1 ? ` on each of ${gpu_count} GPUs, from` : " on";
  const memory = data.resources.vram_gb === null ? "All memory" : `${data.resources.vram_gb} GB`;
  const facts: [string, string | null][] = [
    ["Asked for", `${memory}${each} ${wanted}${settings && `, ${settings}`}`],
    ["GPU", (attempt && gpuList(attempt.gpu_uuids, names)) || null],
    [
      gpu_count > 1 ? "Most used per GPU" : "Most used",
      data.peak_memory_mb === null ? null : gigabytes(data.peak_memory_mb),
    ],
    ["Group", data.group],
    ["Priority", data.priority],
    ["Submitted", moment(data.created_at)],
    ["Submitted with", data.submitted_by && `the key "${data.submitted_by}"`],
    ["Started", attempt?.started_at ? moment(attempt.started_at) : null],
    [
      "Ran for",
      attempt?.started_at
        ? duration(secondsBetween(attempt.started_at, attempt.finished_at, now))
        : null,
    ],
    [
      "Time limit",
      data.execution.timeout_seconds ? duration(data.execution.timeout_seconds) : null,
    ],
    [
      "Attempt",
      attempt && (data.execution.retries > 0 || attempt.attempt_number > 1)
        ? `${attempt.attempt_number}, with ${data.execution.retries} automatic ${data.execution.retries === 1 ? "retry" : "retries"} allowed`
        : null,
    ],
    ["Exit code", attempt?.exit_code != null ? String(attempt.exit_code) : null],
    ["Directory", data.working_dir],
    ["Variables", data.environment_variables.join(", ") || null],
    ["ID", data.id],
  ];

  return (
    <>
      <div className="job-head">
        <div>
          <h1>{jobTitle(data)}</h1>
          <p className="lede">
            <Status status={data.status} />
            {["RUNNING", "PAUSING", "PAUSED"].includes(data.status) && (
              <Progress percent={data.progress_percent} />
            )}
            {data.status === "RUNNING" && data.progress_message}
            {data.status === "RETRY_WAIT" && data.retry_at && `at ${moment(data.retry_at)}`}
            {data.status === "PAUSING" && "Waiting for it to save its work"}
          </p>
        </div>
        <div className="actions">
          {!mayChange ? null : confirming ? (
            <>
              <span>Stop this job? Its unsaved work is lost.</span>
              <button type="button" className="danger" onClick={() => send("cancel")}>
                Stop job
              </button>
              <button type="button" onClick={() => setConfirming(false)}>
                Keep it
              </button>
            </>
          ) : (
            <>
              {canRetry(data.status) && (
                <button type="button" disabled={action.busy} onClick={() => send("retry")}>
                  {data.status === "RETRY_WAIT" ? "Try again now" : "Try again"}
                </button>
              )}
              {canPause(data) && (
                <button type="button" disabled={action.busy} onClick={() => send("pause")}>
                  Pause
                </button>
              )}
              {canResume(data.status) && (
                <button type="button" disabled={action.busy} onClick={() => send("resume")}>
                  {data.status === "PAUSING" ? "Do not pause" : "Resume"}
                </button>
              )}
              {canCancel(data.status) && (
                <button type="button" disabled={action.busy} onClick={() => setConfirming(true)}>
                  Stop job
                </button>
              )}
            </>
          )}
        </div>
      </div>
      {action.error && (
        <p className="problem" role="alert">
          {action.error}
        </p>
      )}
      {data.error_message && <p className="notice bad">{data.error_message}</p>}
      <pre className="command">{commandLine(data.command)}</pre>
      <div className="job-body">
        <LogViewer
          path={path}
          attempts={attempt?.attempt_number ?? 0}
          active={!hasEnded(data.status)}
        />
        <aside>
          <dl>
            {facts.map(
              ([label, value]) =>
                value !== null && (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ),
            )}
          </dl>
          <h2>What happened</h2>
          <ol className="events">
            {events.data?.items.map((event) => (
              <li key={event.sequence}>
                <time dateTime={event.created_at}>{moment(event.created_at)}</time>
                <span>{describeEvent(event, names)}</span>
              </li>
            ))}
          </ol>
        </aside>
      </div>
    </>
  );
}
