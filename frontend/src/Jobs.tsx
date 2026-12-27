import { usePolled } from "./api";
import { duration, jobTitle, moment, secondsBetween } from "./format";
import { Pending, Progress, Status, useTicking } from "./parts";
import { jobLink } from "./router";
import type { JobListResponse, JobStatus, JobSummary } from "./types";

const PAGE = 50;

const GROUPS: Record<string, { label: string; statuses: JobStatus[] }> = {
  all: { label: "All", statuses: [] },
  running: { label: "Running", statuses: ["SCHEDULED", "STARTING", "RUNNING", "PAUSING", "CANCELLING"] },
  waiting: { label: "Waiting", statuses: ["QUEUED", "WAITING", "RETRY_WAIT"] },
  paused: { label: "Paused", statuses: ["PAUSED"] },
  completed: { label: "Completed", statuses: ["COMPLETED"] },
  unsuccessful: { label: "Unsuccessful", statuses: ["FAILED", "TIMED_OUT", "INTERRUPTED"] },
  cancelled: { label: "Cancelled", statuses: ["CANCELLED"] },
};

export function Jobs({ query }: { query: URLSearchParams }) {
  const chosen = query.get("show") ?? "all";
  const group = GROUPS[chosen] ? chosen : "all";
  const page = Math.max(Math.trunc(Number(query.get("page"))) || 1, 1);
  const parameters = new URLSearchParams({
    limit: String(PAGE),
    offset: String((page - 1) * PAGE),
  });
  for (const status of GROUPS[group]!.statuses) parameters.append("status", status);

  const jobs = usePolled<JobListResponse>(`/jobs?${parameters}`, 3000);
  const now = useTicking(jobs.data?.items.some((job) => job.status === "RUNNING") ?? false);
  const total = jobs.data?.pagination.total ?? 0;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const link = (show: string, number = 1) =>
    `#/jobs?show=${show}${number > 1 ? `&page=${number}` : ""}`;

  return (
    <>
      <h1>Jobs</h1>
      <nav className="filters" aria-label="Show">
        {Object.entries(GROUPS).map(([name, { label }]) => (
          <a key={name} href={link(name)} aria-current={name === group ? "true" : undefined}>
            {label}
          </a>
        ))}
      </nav>
      {!jobs.data ? (
        <Pending error={jobs.error} />
      ) : jobs.data.items.length === 0 ? (
        <p className="empty">
          {page > 1 ? (
            <>
              There are no jobs this far back. <a href={link(group)}>Go to the first page</a>
            </>
          ) : group === "all" ? (
            <>
              No jobs yet. Submit one with <code>gpuqueue submit --vram 8 -- COMMAND</code>
            </>
          ) : (
            "No jobs like this."
          )}
        </p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Job</th>
                <th>Status</th>
                <th>Priority</th>
                <th>Submitted</th>
                <th>Ran for</th>
              </tr>
            </thead>
            <tbody>
              {jobs.data.items.map((job) => (
                <Row key={job.id} job={job} now={now} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pages > 1 && (
        <nav className="pages" aria-label="Pages">
          {page > 1 && <a href={link(group, page - 1)}>Newer</a>}
          <span className="quiet">
            Page {page} of {pages}, {total} jobs
          </span>
          {page < pages && <a href={link(group, page + 1)}>Older</a>}
        </nav>
      )}
    </>
  );
}

function Row({ job, now }: { job: JobSummary; now: number }) {
  // From an earlier attempt if the job is now waiting for another.
  const ran = job.started_at && (job.finished_at || job.status === "RUNNING");
  return (
    <tr>
      <td>
        <a href={jobLink(job.id)}>{jobTitle(job)}</a>
        {job.group && <span className="quiet"> {job.group}</span>}
        {job.error_message && <span className="quiet reason">{job.error_message}</span>}
      </td>
      <td>
        <Status status={job.status} />
        {job.status === "RUNNING" && <Progress percent={job.progress_percent} />}
      </td>
      <td>{job.priority}</td>
      <td>{moment(job.created_at)}</td>
      <td>{ran ? duration(secondsBetween(job.started_at!, job.finished_at, now)) : ""}</td>
    </tr>
  );
}
