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

/** The GPUQueue mark: a queue of jobs inside a GPU. Same drawing as icon.svg. */
export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg className="logo" viewBox="0 0 64 64" width={size} height={size} aria-hidden="true" focusable="false">
      <rect width="64" height="64" rx="14" fill="#17212b" />
      <path
        d="M24 9v6M32 9v6M40 9v6M24 49v6M32 49v6M40 49v6M9 24h6M9 32h6M9 40h6M49 24h6M49 32h6M49 40h6"
        stroke="#8fa0ae"
        strokeWidth="3"
        strokeLinecap="round"
      />
      <rect x="16.5" y="16.5" width="31" height="31" rx="5" fill="#1f2c38" stroke="#cfd8df" strokeWidth="3" />
      <rect x="22" y="23" width="20" height="4.5" rx="2.25" fill="#338ced" />
      <rect x="22" y="29.75" width="14" height="4.5" rx="2.25" fill="#338ced" fillOpacity=".7" />
      <rect x="22" y="36.5" width="8" height="4.5" rx="2.25" fill="#338ced" fillOpacity=".45" />
    </svg>
  );
}
