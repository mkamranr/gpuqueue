import { type ReactNode, useEffect, useState } from "react";
import type { ApiError } from "./api";
import { STATUS_LABELS } from "./format";
import type { JobStatus } from "./types";

const SHAPES: Record<string, ReactNode> = {
  wait: <circle cx="6" cy="6" r="4" fill="none" strokeWidth="2" />,
  run: <path d="M3 1.5v9l7.5-4.5z" />,
  good: <path d="M1.5 6.5l3 3 6-7" fill="none" strokeWidth="2" />,
  bad: <path d="M2 2l8 8M10 2l-8 8" fill="none" strokeWidth="2" />,
  late: <path d="M6 1v6M6 9.5v1.5" fill="none" strokeWidth="2" />,
  pause: <path d="M4 2v8M8 2v8" fill="none" strokeWidth="2" />,
  off: <path d="M2 6h8" fill="none" strokeWidth="2" />,
};

const KIND: Record<JobStatus, keyof typeof SHAPES> = {
  QUEUED: "wait",
  WAITING: "wait",
  RETRY_WAIT: "wait",
  SCHEDULED: "run",
  STARTING: "run",
  RUNNING: "run",
  PAUSING: "pause",
  PAUSED: "pause",
  CANCELLING: "off",
  CANCELLED: "off",
  COMPLETED: "good",
  FAILED: "bad",
  TIMED_OUT: "late",
  INTERRUPTED: "late",
};

/** A status as a shape and a word, so that it never depends on colour. */
export function Status({ status }: { status: JobStatus }) {
  const kind = KIND[status];
  return (
    <span className={`status ${kind}`}>
      <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">
        {SHAPES[kind]}
      </svg>
      {STATUS_LABELS[status]}
    </span>
  );
}

export function Progress({ percent }: { percent: number | null }) {
  if (percent === null) return null;
  return (
    <span className="progress">
      <progress max={100} value={percent} aria-label="Progress" />
      {Math.floor(percent)}%
    </span>
  );
}

/** Shown while there is nothing to show yet. */
export function Pending({ error }: { error: ApiError | null }) {
  if (error) {
    return (
      <p className="empty" role="alert">
        {error.message}
      </p>
    );
  }
  return <p className="empty">Loading</p>;
}

/** Render again every second while `active`, for running times. */
export function useTicking(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}
