import { usePolled } from "./api";
import { gigabytes, jobTitle, moment } from "./format";
import { LastHour } from "./LastHour";
import { MemoryMap } from "./MemoryMap";
import { jobLink } from "./router";
import { Pending } from "./parts";
import type { GPUListResponse, QueueResponse, SystemInfoResponse } from "./types";

export function Overview() {
  const gpus = usePolled<GPUListResponse>("/gpus", 2000);
  const queue = usePolled<QueueResponse>("/queue", 2000);
  const info = usePolled<SystemInfoResponse>("/system/info", null);

  if (!gpus.data || !queue.data) return <Pending error={gpus.error ?? queue.error} />;
  const { retrying, waiting, waiting_total, assigned } = queue.data;
  const total = gpus.data.items.reduce((sum, gpu) => sum + gpu.total_memory_mb, 0);
  const reserved = gpus.data.items.reduce(
    (sum, gpu) =>
      sum + (gpu.reservations.exclusive ? gpu.total_memory_mb : gpu.reservations.declared_memory_mb),
    0,
  );
  return (
    <>
      <h1>
        {gpus.data.items.length === 0
          ? "No GPUs found yet"
          : `${gigabytes(reserved)} of ${gigabytes(total)} reserved`}
      </h1>
      <p className="lede">
        {assigned.length === 0 ? "No jobs are running" : `${count(assigned.length, "job")} running`}
        {waiting_total === 0 ? " and none are waiting." : `, ${waiting_total} waiting.`}
      </p>
      <MemoryMap
        gpus={gpus.data.items}
        assigned={assigned}
        waiting={waiting}
        marginMb={(info.data?.job_limits.gpu_safety_margin_gb ?? 0) * 1024}
        onChanged={gpus.refresh}
      />
      {waiting_total > waiting.length && (
        <p className="quiet">
          And {waiting_total - waiting.length} more. <a href="#/jobs?show=waiting">See all</a>
        </p>
      )}
      {retrying.length > 0 && (
        <section>
          <h2>Trying again soon</h2>
          <ul className="retrying">
            {retrying.map((job) => (
              <li key={job.id}>
                <a href={jobLink(job.id)}>{jobTitle(job)}</a>
                {job.retry_at && ` at ${moment(job.retry_at)}`}
                {job.error_message && <span className="quiet"> {job.error_message}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {gpus.data.items.length > 0 && <LastHour gpus={gpus.data.items} />}
    </>
  );
}

const count = (number: number, noun: string): string =>
  `${number} ${noun}${number === 1 ? "" : "s"}`;
