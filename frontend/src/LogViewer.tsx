import { useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError, request, SessionContext } from "./api";
import { plainLog } from "./format";
import type { LogResponse, LogStream } from "./types";

const FIRST_LINES = 2000;
const CHUNK = 256 * 1024;
/** Characters kept in the page. The rest stays available on the command line. */
export const MOST_TEXT = 1_000_000;

interface Props {
  path: string;
  /** Number of the latest attempt, or 0 before the first. */
  attempts: number;
  active: boolean;
}

interface Log {
  text: string;
  cut: boolean;
  loaded: boolean;
  error: string | null;
}

const EMPTY: Log = { text: "", cut: false, loaded: false, error: null };

export function LogViewer({ path, attempts, active }: Props) {
  const [stream, setStream] = useState<LogStream>("stdout");
  const [chosen, setChosen] = useState<number | null>(null);
  const attempt = chosen ?? attempts;
  const live = active && attempt === attempts;
  const log = useLog(path, stream, attempt, live);
  const box = useRef<HTMLPreElement>(null);
  const [following, setFollowing] = useState(true);

  useLayoutEffect(() => {
    if (following && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [log.text, following]);

  return (
    <section className="log" aria-label="Output">
      <div className="log-head">
        <div className="filters">
          {(["stdout", "stderr"] as const).map((name) => (
            <button
              key={name}
              type="button"
              aria-pressed={stream === name}
              onClick={() => setStream(name)}
            >
              {name === "stdout" ? "Output" : "Error output"}
            </button>
          ))}
        </div>
        {attempts > 1 && (
          <label>
            Attempt{" "}
            <select value={attempt} onChange={(event) => setChosen(Number(event.target.value))}>
              {Array.from({ length: attempts }, (_, index) => (
                <option key={index + 1}>{index + 1}</option>
              ))}
            </select>
          </label>
        )}
        {!following && (
          <button type="button" className="plain" onClick={() => setFollowing(true)}>
            Jump to the end
          </button>
        )}
      </div>
      {log.error && (
        <p className="problem" role="alert">
          {log.error}
        </p>
      )}
      {log.cut && <p className="quiet">Only the end is shown. The command line has all that was kept.</p>}
      <pre
        ref={box}
        tabIndex={0}
        onScroll={({ currentTarget: at }) =>
          setFollowing(at.scrollHeight - at.scrollTop - at.clientHeight < 24)
        }
      >
        {log.text === "" && log.loaded ? (
          <span className="quiet">
            {attempts === 0
              ? "Output appears here once the job starts."
              : live
                ? "Nothing yet. Python holds output back unless PYTHONUNBUFFERED=1 is set."
                : "Nothing was written."}
          </span>
        ) : (
          plainLog(log.text)
        )}
      </pre>
    </section>
  );
}

function useLog(path: string, stream: LogStream, attempt: number, live: boolean): Log {
  const { key, onRejected } = useContext(SessionContext);
  const [log, setLog] = useState<Log>(EMPTY);
  const rejected = useRef(onRejected);
  rejected.current = onRejected;
  const isLive = useRef(live);
  isLive.current = live;

  useEffect(() => {
    setLog(EMPTY);
    if (attempt === 0) {
      setLog({ ...EMPTY, loaded: true });
      return;
    }
    const abort = new AbortController();
    const base = `${path}/logs?stream=${stream}&attempt=${attempt}&limit=${CHUNK}`;
    let next: number | null = null;
    let timer: number | undefined;

    async function load() {
      window.clearTimeout(timer);
      timer = undefined;
      // Read before asking: output written before the end is then certain to be included.
      const more = isLive.current;
      let behind = false;
      try {
        const from: string = next === null ? `&tail=${FIRST_LINES}` : `&offset=${next}`;
        const answer = await request<LogResponse>(key, base + from, { signal: abort.signal });
        if (abort.signal.aborted) return;
        const skipped = answer.offset > (next ?? 0);
        next = answer.next_offset;
        behind = answer.next_offset < answer.end_offset;
        setLog((previous) => {
          const text = previous.text + answer.text;
          const cut = previous.cut || skipped || text.length > MOST_TEXT;
          return { text: text.slice(-MOST_TEXT), cut, loaded: true, error: null };
        });
      } catch (error) {
        if (abort.signal.aborted || !(error instanceof ApiError)) return;
        if (error.status === 401) return rejected.current();
        setLog((previous) => ({ ...previous, error: error.message }));
        timer = window.setTimeout(load, 3000);
        return;
      }
      if (behind) timer = window.setTimeout(load, 0);
      else if (more) timer = window.setTimeout(load, document.hidden ? 10_000 : 1000);
    }

    void load();
    return () => {
      abort.abort();
      window.clearTimeout(timer);
    };
  }, [key, path, stream, attempt]);

  return log;
}
