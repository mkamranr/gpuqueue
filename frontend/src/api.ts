import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { IdentityResponse } from "./types";

const STORAGE_KEY = "gpuqueue.api_key";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function loadKey(): string | null {
  return sessionStorage.getItem(STORAGE_KEY) ?? localStorage.getItem(STORAGE_KEY);
}

export function saveKey(key: string, remember: boolean): void {
  forgetKey();
  (remember ? localStorage : sessionStorage).setItem(STORAGE_KEY, key);
}

export function forgetKey(): void {
  sessionStorage.removeItem(STORAGE_KEY);
  localStorage.removeItem(STORAGE_KEY);
}

export async function request<T>(
  key: string | null,
  path: string,
  options: { method?: string; signal?: AbortSignal } = {},
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method: options.method ?? "GET",
      signal: options.signal ?? null,
      headers: key === null ? {} : { Authorization: `Bearer ${key}` },
    });
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new ApiError(0, "The GPUQueue daemon does not answer.");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const message = (body as { error?: { message?: string } } | null)?.error?.message;
    throw new ApiError(response.status, message ?? `The daemon answered with ${response.status}.`);
  }
  return (await response.json()) as T;
}

export interface Session {
  key: string | null;
  identity: IdentityResponse;
  /** Called when the daemon no longer accepts the key. */
  onRejected: () => void;
}

export const SessionContext = createContext<Session>({
  key: null,
  identity: { name: "", role: "viewer" },
  onRejected: () => {},
});

/** What the key allows. The daemon checks this too; here it only decides which buttons to show. */
export function useRights(): { admin: boolean; job: (submittedBy: string | null) => boolean } {
  const { name, role } = useContext(SessionContext).identity;
  const admin = role === "admin";
  return {
    admin,
    job: (submittedBy) => admin || (role === "submitter" && submittedBy === name),
  };
}

export interface Polled<T> {
  /** The latest answer. It is kept when a later request fails. */
  data: T | null;
  error: ApiError | null;
  refresh: () => void;
}

/** Load `path` now and every `interval` ms, but not while the page is hidden. */
export function usePolled<T>(path: string, interval: number | null): Polled<T> {
  const { key, onRejected } = useContext(SessionContext);
  const [state, setState] = useState<{ path: string; data: T | null; error: ApiError | null }>({
    path,
    data: null,
    error: null,
  });
  const [round, setRound] = useState(0);
  const rejected = useRef(onRejected);
  rejected.current = onRejected;

  useEffect(() => {
    const abort = new AbortController();
    let timer: number | undefined;

    async function load() {
      window.clearTimeout(timer);
      try {
        const data = await request<T>(key, path, { signal: abort.signal });
        if (abort.signal.aborted) return;
        setState({ path, data, error: null });
      } catch (error) {
        if (abort.signal.aborted || !(error instanceof ApiError)) return;
        if (error.status === 401) {
          rejected.current();
          return;
        }
        setState((previous) => ({
          path,
          data: previous.path === path ? previous.data : null,
          error,
        }));
      }
      if (interval !== null && !document.hidden) timer = window.setTimeout(load, interval);
    }
    function onVisible() {
      window.clearTimeout(timer);
      if (!document.hidden) void load();
    }

    void load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      abort.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [key, path, interval, round]);

  const refresh = useCallback(() => setRound((value) => value + 1), []);
  const current = state.path === path;
  return { data: current ? state.data : null, error: current ? state.error : null, refresh };
}

/** Send a change. `run` resolves to whether it was accepted. */
export function useAction(): {
  run: (path: string) => Promise<boolean>;
  busy: boolean;
  error: string | null;
} {
  const { key, onRejected } = useContext(SessionContext);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(path: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      await request(key, path, { method: "POST" });
      return true;
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) onRejected();
      setError(caught instanceof Error ? caught.message : String(caught));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { run, busy, error };
}
