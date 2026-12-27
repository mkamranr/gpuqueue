import { useState } from "react";
import { usePolled } from "./api";
import { duration, gpuLabel } from "./format";
import { Pending } from "./parts";
import type { DayStatistics, GPUListResponse, StatisticsResponse } from "./types";

const RANGES = [7, 30, 90];

/** From the bottom of a column to its top. The order keeps neighbours distinguishable. */
const OUTCOMES = [
  ["COMPLETED", "Completed"],
  ["TIMED_OUT", "Timed out"],
  ["INTERRUPTED", "Interrupted"],
  ["FAILED", "Failed"],
  ["CANCELLED", "Cancelled"],
] as const;

export function History({ query }: { query: URLSearchParams }) {
  const wanted = Number(query.get("days"));
  const days = RANGES.includes(wanted) ? wanted : 7;
  const offset = -new Date().getTimezoneOffset();
  const statistics = usePolled<StatisticsResponse>(
    `/system/statistics?days=${days}&utc_offset_minutes=${offset}`,
    30_000,
  );
  const gpus = usePolled<GPUListResponse>("/gpus", null);

  return (
    <>
      <h1>History</h1>
      <nav className="filters" aria-label="Period">
        {RANGES.map((range) => (
          <a
            key={range}
            href={`#/history?days=${range}`}
            aria-current={range === days ? "true" : undefined}
          >
            Last {range} days
          </a>
        ))}
      </nav>
      {statistics.data ? (
        <Report data={statistics.data} gpus={gpus.data} />
      ) : (
        <Pending error={statistics.error} />
      )}
    </>
  );
}

export function successRate(days: DayStatistics[]): number | null {
  // Cancelling is somebody's choice, which says nothing about whether jobs succeed.
  const sum = (names: string[]) =>
    days.reduce((total, day) => total + names.reduce((n, name) => n + (day.outcomes[name] ?? 0), 0), 0);
  const completed = sum(["COMPLETED"]);
  const judged = completed + sum(["FAILED", "TIMED_OUT", "INTERRUPTED"]);
  return judged === 0 ? null : completed / judged;
}

function Report({ data, gpus }: { data: StatisticsResponse; gpus: GPUListResponse | null }) {
  const rate = successRate(data.days);
  const total = data.days.reduce(
    (sum, day) => sum + Object.values(day.outcomes).reduce((a, b) => a + b, 0),
    0,
  );
  const busiest = Math.max(...data.gpus.map((gpu) => gpu.job_seconds), 1);
  const name = (uuid: string) => {
    const gpu = gpus?.items.find((item) => item.uuid === uuid);
    return gpu ? gpuLabel(gpu) : uuid;
  };
  return (
    <>
      <dl className="figures">
        <Figure label="Jobs ended" value={String(total)} note="in this period" />
        <Figure
          label="Succeeded"
          // Never round up to 100%.
          value={rate === null ? "None yet" : `${Math.floor(rate * 100)}%`}
          note="not counting cancelled jobs"
        />
        <Figure
          label="Usual wait"
          value={data.wait_seconds.median === null ? "None yet" : duration(data.wait_seconds.median)}
          note={
            data.wait_seconds.p95 === null
              ? "before starting"
              : `before starting; 95% within ${duration(data.wait_seconds.p95)}`
          }
        />
        <Figure
          label="Usual run"
          value={data.run_seconds.median === null ? "None yet" : duration(data.run_seconds.median)}
          note={
            data.run_seconds.p95 === null
              ? "from start to end"
              : `from start to end; 95% within ${duration(data.run_seconds.p95)}`
          }
        />
      </dl>
      <section>
        <h2>How jobs ended, by day</h2>
        {total === 0 ? (
          <p className="empty">No jobs ended in this period.</p>
        ) : (
          <Columns days={data.days} />
        )}
      </section>
      {data.gpus.length > 0 && (
        <section>
          <h2>Time jobs ran on each GPU</h2>
          <ul className="bars">
            {data.gpus.map((gpu) => (
              <li key={gpu.uuid}>
                <span>{name(gpu.uuid)}</span>
                <span className="bar-space">
                  <span className="bar" style={{ width: `${(gpu.job_seconds / busiest) * 100}%` }} />
                  <span className="bar-value">{duration(gpu.job_seconds)}</span>
                </span>
              </li>
            ))}
          </ul>
          <p className="quiet">Jobs that share a GPU each count in full.</p>
        </section>
      )}
    </>
  );
}

function Figure({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        <strong>{value}</strong>
        <span className="quiet">{note}</span>
      </dd>
    </div>
  );
}

/** A round number at or above `value` that divides into four whole steps. */
export function axisMaximum(value: number): number {
  for (let size = 1; ; size *= 10) {
    for (const step of [1, 2, 5]) if (step * size * 4 >= value) return step * size * 4;
  }
}

const dayLabel = (date: string): string =>
  // The date alone, whatever the time zone of the reader.
  new Date(`${date}T12:00:00`).toLocaleDateString([], { day: "numeric", month: "short" });

function Columns({ days }: { days: DayStatistics[] }) {
  const [picked, setPicked] = useState<string | null>(null);
  const totals = days.map((day) => OUTCOMES.reduce((sum, [key]) => sum + (day.outcomes[key] ?? 0), 0));
  const maximum = axisMaximum(Math.max(...totals));
  const every = Math.ceil(days.length / 7);
  const present = OUTCOMES.filter(([key]) => days.some((day) => (day.outcomes[key] ?? 0) > 0));
  const describe = (day: DayStatistics) =>
    present.map(([key, label]) => `${label} ${day.outcomes[key] ?? 0}`).join(", ");

  return (
    <>
      <p className="key">
        {present.map(([key, label]) => (
          <span key={key}>
            <span className={`swatch ${key}`} /> {label}
          </span>
        ))}
      </p>
      <div className="columns">
        <div className="scale" aria-hidden="true">
          {[4, 3, 2, 1, 0].map((step) => (
            <span key={step}>{(maximum / 4) * step}</span>
          ))}
        </div>
        <div className="days">
          {days.map((day, index) => (
            <div
              key={day.date}
              className="day"
              tabIndex={0}
              role="img"
              aria-label={`${dayLabel(day.date)}: ${describe(day)}`}
              onPointerEnter={() => setPicked(day.date)}
              onPointerLeave={() => setPicked(null)}
              onFocus={() => setPicked(day.date)}
              onBlur={() => setPicked(null)}
            >
              <div className="column">
                {present
                  .filter(([key]) => (day.outcomes[key] ?? 0) > 0)
                  .map(([key]) => (
                    <span
                      key={key}
                      className={`part ${key}`}
                      style={{ height: `${((day.outcomes[key] ?? 0) / maximum) * 100}%` }}
                    />
                  ))}
              </div>
              {(days.length - 1 - index) % every === 0 && (
                <span className="date">{dayLabel(day.date)}</span>
              )}
              {picked === day.date && (
                <div className={index > days.length / 2 ? "tip before" : "tip"}>
                  <span>{dayLabel(day.date)}</span>
                  {present.map(([key, label]) => (
                    <span key={key}>
                      <strong>{day.outcomes[key] ?? 0}</strong> {label}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
      <details>
        <summary>Show as a table</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Day</th>
                {OUTCOMES.map(([key, label]) => (
                  <th key={key}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {days.toReversed().map((day) => (
                <tr key={day.date}>
                  <td>{dayLabel(day.date)}</td>
                  {OUTCOMES.map(([key]) => (
                    <td key={key}>{day.outcomes[key] ?? 0}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}
