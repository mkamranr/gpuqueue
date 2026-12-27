import type {
  EventResponse,
  GPUResponse,
  JobResponse,
  JobStatus,
  QueuedJobResponse,
  RejectionResponse,
} from "./types";

export const STATUS_LABELS: Record<JobStatus, string> = {
  QUEUED: "Queued",
  WAITING: "Waiting",
  SCHEDULED: "Assigned",
  STARTING: "Starting",
  RUNNING: "Running",
  PAUSING: "Pausing",
  PAUSED: "Paused",
  CANCELLING: "Stopping",
  RETRY_WAIT: "Retrying soon",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
  TIMED_OUT: "Timed out",
  INTERRUPTED: "Interrupted",
};

const ENDED: ReadonlySet<JobStatus> = new Set([
  "COMPLETED",
  "FAILED",
  "CANCELLED",
  "TIMED_OUT",
  "INTERRUPTED",
]);

export const hasEnded = (status: JobStatus): boolean => ENDED.has(status);
export const canRetry = (status: JobStatus): boolean =>
  ["FAILED", "TIMED_OUT", "INTERRUPTED", "RETRY_WAIT"].includes(status);
export const canCancel = (status: JobStatus): boolean =>
  !hasEnded(status) && status !== "CANCELLING";
export const canPause = (job: JobResponse): boolean =>
  ["QUEUED", "WAITING", "RETRY_WAIT"].includes(job.status) ||
  (job.status === "RUNNING" && job.execution.pausable);
export const canResume = (status: JobStatus): boolean => ["PAUSED", "PAUSING"].includes(status);

export const jobTitle = (job: { id: string; name: string | null }): string =>
  job.name ?? job.id.slice(0, 8);

export function gigabytes(mb: number): string {
  const value = mb / 1024;
  return `${value >= 100 ? Math.round(value) : Number(value.toFixed(1))} GB`;
}

/** Two units at most: "3 s", "4 min 5 s", "2 h 3 min", "5 d 1 h". */
export function duration(seconds: number): string {
  const whole = Math.max(Math.round(seconds), 0);
  const units: [number, string][] = [
    [86400, "d"],
    [3600, "h"],
    [60, "min"],
    [1, "s"],
  ];
  const first = units.findIndex(([size]) => whole >= size);
  if (first === -1) return "0 s";
  const parts: string[] = [];
  let rest = whole;
  for (const [size, name] of units.slice(first, first + 2)) {
    const count = Math.floor(rest / size);
    rest -= count * size;
    if (count > 0) parts.push(`${count} ${name}`);
  }
  return parts.join(" ");
}

export function secondsBetween(start: string, end: string | null, now = Date.now()): number {
  return Math.max(((end ? Date.parse(end) : now) - Date.parse(start)) / 1000, 0);
}

export function moment(iso: string, now = new Date()): string {
  const date = new Date(iso);
  const time: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString([], { ...time, second: "2-digit" });
  }
  return date.toLocaleString([], { day: "numeric", month: "short", ...time });
}

/** Quote a command the way a shell would need it. */
export function commandLine(command: string[]): string {
  return command
    .map((part) =>
      /^[\w@%+=:,./-]+$/.test(part) ? part : `'${part.replaceAll("'", `'"'"'`)}'`,
    )
    .join(" ");
}

/** Remove colour codes, and keep only the last state of lines that programs redraw. */
export function plainLog(text: string): string {
  return (
    text
      // oxlint-disable-next-line no-control-regex
      .replace(/\u001b(?:\[[0-?]*[ -/]*[@-~]|\][^\u0007\u001b]*(?:\u0007|\u001b\\)|[@-Z\\^_])/g, "")
      .replaceAll("\r\n", "\n")
      .split("\n")
      .map((line) => {
        const end = line.endsWith("\r") ? line.length - 1 : line.length;
        return line.slice(line.lastIndexOf("\r", end - 1) + 1, end);
      })
      .join("\n")
  );
}

export type GpuNames = ReadonlyMap<string, string>;

/** "GPU 0" on the daemon's own machine and "GPU 0 on render-box" on another. */
export const gpuLabel = (gpu: GPUResponse): string =>
  gpu.worker === null ? `GPU ${gpu.index}` : `GPU ${gpu.index} on ${gpu.worker}`;

export const gpuNames = (gpus: GPUResponse[]): GpuNames =>
  new Map(gpus.map((gpu) => [gpu.uuid, gpuLabel(gpu)]));

const gpuName = (gpu: string, names: GpuNames): string => names.get(gpu) ?? gpu;

/** "GPU 0", "GPU 0 and GPU 2". */
export function gpuList(uuids: string[], names: GpuNames): string {
  const all = uuids.map((uuid) => gpuName(uuid, names));
  return all.length < 2 ? all.join("") : `${all.slice(0, -1).join(", ")} and ${all.at(-1)}`;
}

function rejection(item: RejectionResponse, names: GpuNames): string {
  const gpu = gpuName(item.gpu, names);
  switch (item.code) {
    case "INSUFFICIENT_MEMORY":
      return `${gpu} has ${gigabytes(item.available_mb ?? 0)} to give`;
    case "EXCEEDS_CAPACITY":
      return `${gpu} can never give more than ${gigabytes(item.usable_mb ?? 0)}`;
    case "EXCLUSIVELY_RESERVED":
      return `one job has all of ${gpu}`;
    case "IN_USE":
      return `${gpu} is running other jobs`;
    case "DISABLED":
      return `${gpu} is turned off for new jobs`;
    case "UNREADABLE":
      return `${gpu} cannot be read`;
    case "SAME_GROUP":
      return `${gpu} already runs a job of its group`;
    case "KEPT_FREE":
      return `${gpu} is being kept free for a job that has waited longer`;
    case "NOT_DETECTED":
      return `${gpu} is not there`;
    default:
      return `${gpu}: ${item.code}`;
  }
}

const REASONS: Record<string, string> = {
  TELEMETRY_UNAVAILABLE: "Waiting for the first GPU reading",
  TELEMETRY_STALE: "GPU readings have stopped arriving",
  GPU_BACKEND_UNAVAILABLE: "The NVIDIA driver does not answer",
  UNBOUNDED_JOBS_DISABLED: "It does not say how much memory it needs, which is not allowed here",
  NO_ELIGIBLE_GPU: "No GPU is suitable",
  BEHIND_ANOTHER_JOB: "Waits for its turn behind another job",
};

/** What is wrong with one machine as a whole. */
function machineProblem(machine: string, reason: string): string {
  const name = machine === "local" ? "this machine" : `worker ${machine}`;
  switch (reason) {
    case "WORKER_UNAVAILABLE":
      return `${name} is not connected`;
    case "WORKER_DISABLED":
      return `${name} is turned off for new jobs`;
    case "GPU_BACKEND_UNAVAILABLE":
      return `the GPU driver on ${name} does not answer`;
    default:
      return `there are no current GPU readings from ${name}`;
  }
}

function machineProblems(details: Record<string, unknown>): string[] {
  const machines = Array.isArray(details.machines) ? details.machines : [];
  return machines.map((item: { machine: string; reason: string }) =>
    machineProblem(item.machine, item.reason),
  );
}

const sentence = (parts: string[]): string => {
  const text = parts.join("; ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** Reasons that come with figures or names. */
function withFigures(reason: string, details: Record<string, unknown>): string | null {
  if (typeof details.worker === "string") return sentence([machineProblem(details.worker, reason)]);
  if (reason === "WORKER_UNAVAILABLE") {
    return sentence(machineProblems(details)) || "No machine is connected";
  }
  const [allowed, used] = [Number(details.allowed), Number(details.in_use)];
  if (reason === "NOT_ENOUGH_GPUS") {
    const suitable = Number(details.gpus_suitable);
    return `Needs ${details.gpus_needed} GPUs at once, and ${suitable || "none"} ${suitable > 1 ? "are" : "is"} suitable now`;
  }
  if (reason !== "QUOTA_EXCEEDED") return null;
  switch (details.limit) {
    case "max_jobs":
      return `Its group already runs ${used} of ${allowed} jobs allowed`;
    case "max_gpus":
      return `Its group already uses ${used} of ${allowed} GPUs allowed`;
    case "max_vram_gb":
      return `Its group already has ${gigabytes(used)} of ${gigabytes(allowed)} allowed`;
    default:
      return "Its group has reached its quota";
  }
}

export function whyWaiting(item: QueuedJobResponse, names: GpuNames): string {
  if (item.reason === null) return "Starting next";
  const figures = withFigures(item.reason, item.details);
  if (item.reason === "QUOTA_EXCEEDED" && figures) return figures;
  if (item.gpus.length === 0) return figures ?? REASONS[item.reason] ?? item.reason;
  const elsewhere = machineProblems(item.details);
  // A machine that cannot be asked now may have a larger GPU.
  if (elsewhere.length === 0 && item.gpus.every((gpu) => gpu.code === "EXCEEDS_CAPACITY")) {
    const most = Math.max(...item.gpus.map((gpu) => gpu.usable_mb ?? 0));
    return `Can never start: the most any GPU can give is ${gigabytes(most)}`;
  }
  const every = [...item.gpus.map((gpu) => rejection(gpu, names)), ...elsewhere];
  const more = every.length > 3 ? `; and ${every.length - 3} more` : "";
  const all = sentence(every.slice(0, 3)) + more;
  return figures ? `${figures}. ${all}` : all;
}

function rejectionsOf(payload: Record<string, unknown>): RejectionResponse[] {
  return Array.isArray(payload.gpus) ? (payload.gpus as RejectionResponse[]) : [];
}

/** Describe an event in a sentence. Unknown ones keep their technical name. */
export function describeEvent(event: EventResponse, names: GpuNames): string {
  const { payload } = event;
  const uuids = Array.isArray(payload.gpu_uuids) ? payload.gpu_uuids : [payload.gpu_uuid];
  const gpu = gpuList(uuids.filter((uuid) => typeof uuid === "string"), names) || "a GPU";
  switch (event.event_type) {
    case "job.submitted":
      return "Submitted";
    case "job.queued":
      return "Queued";
    case "job.waiting":
    case "scheduler.no_eligible_gpu": {
      const why = [
        ...rejectionsOf(payload).map((item) => rejection(item, names)),
        ...(payload.reason === "WORKER_UNAVAILABLE" ? [] : machineProblems(payload)),
      ];
      const code = String(payload.reason);
      const figures = withFigures(code, payload);
      if (figures) return `Waiting. ${[figures, ...why].join("; ")}`;
      return `Waiting. ${why.length > 0 ? why.join("; ") : (REASONS[code] ?? code)}`;
    }
    case "scheduler.job_bypassed":
      return "Another job went first, because this one could not start";
    case "scheduler.gpus_kept_free":
      return `Waited long, so ${gpu} is kept free for it`;
    case "job.pause_requested":
      return "Asked to save its work and pause";
    case "job.pause_withdrawn":
      return "Told to carry on";
    case "job.paused":
      return "Paused";
    case "job.scheduled":
      return `Assigned to ${gpu}`;
    case "resource.reserved":
      return typeof payload.reserved_memory_mb === "number"
        ? `Reserved ${gigabytes(payload.reserved_memory_mb)} on ${gpu}`
        : `Reserved all of ${gpu}`;
    case "resource.released":
      return `Gave back its memory on ${gpu}`;
    case "job.starting":
      return "Starting";
    case "job.started":
      return `Running as process ${String(payload.pid)}`;
    case "job.progress_updated": {
      const percent = payload.progress_percent;
      const message = payload.progress_message;
      return ["Progress", percent == null ? "" : `${String(percent)}%`, message ?? ""]
        .filter(Boolean)
        .join(" ");
    }
    case "job.cancellation_requested":
      return "Asked to stop";
    case "job.cancelled":
      return "Cancelled";
    case "job.completed":
      return "Completed";
    case "job.failed":
      return payload.exit_code == null ? "Failed" : `Failed with exit code ${String(payload.exit_code)}`;
    case "job.timed_out":
      return "Stopped for running longer than allowed";
    case "job.interrupted":
      return "Interrupted before it could finish";
    case "job.retry_scheduled":
      return typeof payload.delay_seconds === "number"
        ? `Will be tried again after ${duration(payload.delay_seconds)}`
        : "Queued for another attempt";
    default:
      return event.event_type;
  }
}
