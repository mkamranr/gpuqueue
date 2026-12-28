import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, forgetKey, loadKey, request, saveKey, SessionContext, usePolled } from "./api";
import { History } from "./History";
import { JobPage } from "./JobPage";
import { Jobs } from "./Jobs";
import { Login } from "./Login";
import { Overview } from "./Overview";
import { Logo } from "./parts";
import { useRoute } from "./router";
import type { HealthResponse, IdentityResponse } from "./types";

type Access =
  | { state: "checking" }
  | { state: "locked"; message: string | null }
  | { state: "open"; key: string | null; identity: IdentityResponse };

export function App() {
  const [access, setAccess] = useState<Access>({ state: "checking" });

  /** Without a key, this finds out whether the daemon wants one. */
  const open = useCallback(async (key: string | null): Promise<string | null> => {
    try {
      const identity = await request<IdentityResponse>(key, "/identity");
      if (identity.role === "monitor") {
        return "This key is only for monitoring systems, so it cannot be used here.";
      }
      setAccess({ state: "open", key, identity });
      return null;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        return key === null ? "" : "The daemon does not accept this key.";
      }
      return error instanceof Error ? error.message : String(error);
    }
  }, []);

  useEffect(() => {
    void open(loadKey()).then((problem) => {
      if (problem !== null) setAccess({ state: "locked", message: problem || null });
    });
  }, [open]);

  const key = access.state === "open" ? access.key : null;
  const identity = access.state === "open" ? access.identity : null;
  const session = useMemo(
    () => ({
      key,
      identity: identity ?? { name: "", role: "viewer" as const },
      onRejected: () => {
        forgetKey();
        setAccess({ state: "locked", message: "The daemon no longer accepts this key." });
      },
    }),
    [key, identity],
  );

  if (access.state === "checking") return null;
  if (access.state === "locked") {
    return (
      <Login
        message={access.message}
        onSubmit={async (entered, remember) => {
          const problem = await open(entered);
          if (problem === null) saveKey(entered, remember);
          return problem;
        }}
      />
    );
  }
  return (
    <SessionContext value={session}>
      <Shell
        name={key === null ? null : access.identity.name}
        onLock={
          key === null
            ? null
            : () => {
                forgetKey();
                setAccess({ state: "locked", message: null });
              }
        }
      />
    </SessionContext>
  );
}

function Shell({ name, onLock }: { name: string | null; onLock: (() => void) | null }) {
  const route = useRoute();
  const health = usePolled<HealthResponse>("/health", 5000);
  const backend = health.data?.components.gpu_backend;

  useEffect(() => {
    const names = { overview: "Overview", jobs: "Jobs", job: "Job", history: "History", unknown: "" };
    document.title = names[route.page] ? `${names[route.page]} – GPUQueue` : "GPUQueue";
    window.scrollTo(0, 0);
  }, [route.page, route.id]);

  const link = (href: string, label: string, active: boolean) => (
    <a href={href} aria-current={active ? "page" : undefined}>
      {label}
    </a>
  );
  return (
    <>
      <header className="top">
        <a className="wordmark" href="#/">
          <Logo />
          GPUQueue
        </a>
        <nav aria-label="Main">
          {link("#/", "Overview", route.page === "overview")}
          {link("#/jobs", "Jobs", route.page === "jobs" || route.page === "job")}
          {link("#/history", "History", route.page === "history")}
        </nav>
        <div className="top-end">
          {health.data && <span className="quiet">Version {health.data.version}</span>}
          {name !== null && name !== "main" && <span className="quiet">Signed in as {name}</span>}
          {onLock && (
            <button type="button" className="plain" onClick={onLock}>
              Sign out
            </button>
          )}
        </div>
      </header>
      {health.error && (
        <p className="notice bad" role="alert">
          {health.error.status === 503
            ? "The daemon has a problem, so jobs may not start and what you see may be out of date. Its log says more."
            : "The daemon does not answer, so what you see may be out of date. Trying again."}
        </p>
      )}
      {!health.error && backend && backend.status !== "ok" && (
        <p className="notice warn" role="status">
          No new jobs can start, because the GPUs cannot be read. {backend.detail}
        </p>
      )}
      <main>
        {route.page === "overview" && <Overview />}
        {route.page === "jobs" && <Jobs query={route.query} />}
        {route.page === "job" && <JobPage key={route.id} id={route.id} />}
        {route.page === "history" && <History query={route.query} />}
        {route.page === "unknown" && (
          <p className="empty">
            There is nothing at this address. <a href="#/">Go to the overview</a>
          </p>
        )}
      </main>
    </>
  );
}
