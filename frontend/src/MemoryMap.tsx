import { useAction, useRights } from "./api";
import { duration, gigabytes, gpuNames, jobTitle, moment, secondsBetween, whyWaiting } from "./format";
import { useTicking } from "./parts";
import { jobLink } from "./router";
import type {
  AssignedJobResponse,
  GPUResponse,
  HoldResponse,
  QueuedJobResponse,
  WorkerResponse,
} from "./types";

interface Props {
  hold: HoldResponse | null;
  gpus: GPUResponse[];
  workers: WorkerResponse[];
  assigned: AssignedJobResponse[];
  waiting: QueuedJobResponse[];
  marginMb: number;
  onChanged: () => void;
}

/** Whole gigabytes for the ruler, at most eight steps apart. */
export function rulerTicks(maximumMb: number): number[] {
  const maximum = maximumMb / 1024;
  const step = [1, 2, 4, 8, 16, 32, 64, 128].find((size) => maximum / size <= 8) ?? 256;
  return Array.from({ length: Math.floor(maximum / step) + 1 }, (_, index) => index * step);
}

/**
 * GPUs and waiting jobs drawn to one scale, so that whether a job fits is something to see: a
 * waiting block starts when some GPU has a gap at least as long.
 */
export function MemoryMap({
  gpus,
  workers,
  assigned,
  waiting,
  hold,
  marginMb,
  onChanged,
}: Props) {
  const now = useTicking(assigned.length > 0);
  const names = gpuNames(gpus);
  const scaleMb = Math.max(...gpus.map((gpu) => gpu.total_memory_mb), 1024);
  const width = (mb: number) => `${(Math.min(mb, scaleMb) / scaleMb) * 100}%`;

  const rows = (worker: string | null) =>
    gpus
      .filter((gpu) => gpu.worker === worker)
      .map((gpu) => (
        <GpuRow
          key={gpu.uuid}
          gpu={gpu}
          jobs={assigned.filter((item) => item.gpu_uuid === gpu.uuid)}
          width={width}
          keptFor={hold?.gpu_uuids.includes(gpu.uuid) ? hold.job_id : null}
          marginMb={marginMb}
          now={now}
          onChanged={onChanged}
        />
      ));
  const own = rows(null);

  return (
    <div className="map">
      {(gpus.length > 0 || workers.length > 0) && (
        <section aria-label="GPUs">
          <div className="row ruler" aria-hidden="true">
            <span />
            <div className="track">
              {rulerTicks(scaleMb).map((tick) => (
                <span key={tick} style={{ left: width(tick * 1024) }}>
                  {tick === 0 ? "0 GB" : tick}
                </span>
              ))}
            </div>
          </div>
          {workers.length === 0 ? (
            own
          ) : (
            <>
              {own.length > 0 && (
                <div className="machine" role="group" aria-label="This machine">
                  <h2>This machine</h2>
                  {own}
                </div>
              )}
              {workers.map((worker) => (
                <div
                  key={worker.name}
                  className="machine"
                  role="group"
                  aria-label={worker.name}
                >
                  <MachineHead worker={worker} onChanged={onChanged} />
                  {rows(worker.name)}
                </div>
              ))}
            </>
          )}
          <p className="key">
            <span>
              <span className="swatch reserved" /> Reserved by a job
            </span>
            {marginMb > 0 && (
              <span>
                <span className="swatch margin" /> Always kept free
              </span>
            )}
            <span>
              <span className="swatch used" /> Memory in use, as measured
            </span>
          </p>
        </section>
      )}
      <section aria-label="Waiting jobs">
        <h2>Waiting</h2>
        {waiting.length === 0 ? (
          <p className="empty">
            Nothing is waiting. Submit a job with <code>gpuqueue submit --vram 8 -- COMMAND</code>
          </p>
        ) : (
          <ol className="waiting">
            {waiting.map((item, index) => (
              <li className="row" key={item.job.id}>
                <div className="label">
                  <span>
                    <span className="place">{index + 1}</span>{" "}
                    <a href={jobLink(item.job.id)}>{jobTitle(item.job)}</a>
                  </span>
                  <span className="quiet">
                    {item.job.priority} priority
                    {item.priority_raised_by > 0 && `, raised by ${item.priority_raised_by}`}
                  </span>
                </div>
                <div>
                  <div className="track">
                    <span
                      className={
                        (item.required_memory_mb ?? 0) > scaleMb
                          ? "block wanted endless"
                          : "block wanted"
                      }
                      style={{ width: width(item.required_memory_mb ?? scaleMb) }}
                    >
                      <span className="name">
                        {item.required_memory_mb === null
                          ? item.gpu_count > 1
                            ? "All memory"
                            : "A whole GPU"
                          : gigabytes(item.required_memory_mb)}
                        {item.gpu_count > 1 && ` on each of ${item.gpu_count} GPUs`}
                        {item.exclusive && item.required_memory_mb !== null && ", alone"}
                      </span>
                    </span>
                  </div>
                  <p className="quiet">{whyWaiting(item, names)}</p>
                </div>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}

function MachineHead({ worker, onChanged }: { worker: WorkerResponse; onChanged: () => void }) {
  const action = useAction();
  const { admin } = useRights();
  const { name, status, enabled, detail, last_seen_at } = worker;

  async function toggle() {
    const change = enabled ? "disable" : "enable";
    if (await action.run(`/workers/${encodeURIComponent(name)}/${change}`)) onChanged();
  }

  return (
    <>
      <h2>{name}</h2>
      <p className="quiet facts">
        <span>
          {status === "online" && "Connected."}
          {status === "new" && (
            <>
              Has never connected. Run <code>gpuqueue worker join</code> on it.
            </>
          )}
          {status === "offline" && (
            <strong className="problem">
              Not connected
              {last_seen_at && `, last seen ${moment(last_seen_at)}`}. Its jobs may still be running.
            </strong>
          )}
          {detail && ` ${detail}`}
          {!enabled && " Turned off for new jobs."}
        </span>
        {admin && (
          <button type="button" className="plain" disabled={action.busy} onClick={toggle}>
            {enabled ? "Turn off machine for new jobs" : "Turn on machine for new jobs"}
          </button>
        )}
      </p>
      {action.error && (
        <p className="problem" role="alert">
          {action.error}
        </p>
      )}
    </>
  );
}

function GpuRow({
  gpu,
  jobs,
  width,
  keptFor,
  marginMb,
  now,
  onChanged,
}: {
  gpu: GPUResponse;
  jobs: AssignedJobResponse[];
  width: (mb: number) => string;
  keptFor: string | null;
  marginMb: number;
  now: number;
  onChanged: () => void;
}) {
  const action = useAction();
  const { admin } = useRights();
  const metrics = gpu.telemetry.metrics;
  const facts = [
    metrics?.gpu_utilization_percent != null && `${metrics.gpu_utilization_percent}% load`,
    metrics?.temperature_celsius != null && `${metrics.temperature_celsius} °C`,
    metrics?.power_watts != null && `${Math.round(metrics.power_watts)} W`,
  ].filter(Boolean);

  async function toggle() {
    const change = gpu.enabled ? "disable" : "enable";
    if (await action.run(`/gpus/${encodeURIComponent(gpu.uuid)}/${change}`)) onChanged();
  }

  return (
    <div className={gpu.enabled ? "row" : "row disabled"}>
      <div className="label">
        <strong>GPU {gpu.index}</strong>
        <span className="quiet">{gpu.name}</span>
      </div>
      <div>
        <div className="track gpu" style={{ width: width(gpu.total_memory_mb) }}>
          {jobs.map(({ job, reserved_memory_mb, exclusive }) => {
            const size = reserved_memory_mb ?? gpu.total_memory_mb;
            const detail = reserved_memory_mb === null ? "whole GPU" : gigabytes(size);
            const since = job.started_at ? duration(secondsBetween(job.started_at, null, now)) : "";
            return (
              <a
                key={job.id}
                className="block"
                href={jobLink(job.id)}
                style={{ width: `${Math.min(size / gpu.total_memory_mb, 1) * 100}%` }}
                title={[jobTitle(job), detail, since && `running for ${since}`]
                  .filter(Boolean)
                  .join(", ")}
              >
                <span className="name">{jobTitle(job)}</span>
                <span className="detail">
                  {detail}
                  {exclusive && reserved_memory_mb !== null && ", alone"}
                </span>
                {job.progress_percent !== null && (
                  <span className="done" style={{ width: `${job.progress_percent}%` }} />
                )}
              </a>
            );
          })}
          {marginMb > 0 && (
            <span
              className="margin"
              style={{ width: `${Math.min(marginMb / gpu.total_memory_mb, 1) * 100}%` }}
            />
          )}
        </div>
        {metrics?.used_memory_mb != null && (
          <div className="measured" style={{ width: width(gpu.total_memory_mb) }}>
            <span style={{ width: `${(metrics.used_memory_mb / gpu.total_memory_mb) * 100}%` }} />
          </div>
        )}
        <p className="quiet facts">
          <span>
            {metrics?.used_memory_mb != null && `${gigabytes(metrics.used_memory_mb)} in use. `}
            {facts.length > 0 && `${facts.join(", ")}.`}
            {gpu.telemetry.status === "stale" && " These readings are old."}
            {gpu.telemetry.status === "unavailable" && (gpu.telemetry.detail ?? "Cannot be read.")}
            {!gpu.enabled && " Turned off for new jobs."}
            {keptFor && (
              <>
                {" "}
                Being kept free for <a href={jobLink(keptFor)}>a job that has waited long</a>.
              </>
            )}
          </span>
          {admin && (
            <button type="button" className="plain" disabled={action.busy} onClick={toggle}>
              {gpu.enabled ? "Turn off for new jobs" : "Turn on for new jobs"}
            </button>
          )}
        </p>
        {action.error && (
          <p className="problem" role="alert">
            {action.error}
          </p>
        )}
      </div>
    </div>
  );
}
