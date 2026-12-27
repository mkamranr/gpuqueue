import { type KeyboardEvent, type PointerEvent, useLayoutEffect, useRef, useState } from "react";

export interface Point {
  /** Milliseconds since the epoch. */
  at: number;
  value: number | null;
}

interface Props {
  title: string;
  points: Point[];
  from: number;
  to: number;
  maximum: number;
  /** Values that get a line across the chart. */
  ticks: number[];
  format: (value: number) => string;
  /** A longer distance between two points is drawn as a gap. */
  longestStep: number;
}

const HEIGHT = 96;
const LEFT = 48;
const RIGHT = 10;
const TOP = 6;
const BOTTOM = 20;

/** Split at missing values and long silences, so that a gap is never drawn as a line. */
export function segments(points: Point[], longestStep: number): { at: number; value: number }[][] {
  const result: { at: number; value: number }[][] = [];
  let current: { at: number; value: number }[] = [];
  let last: number | null = null;
  for (const { at, value } of points) {
    if (value === null || (last !== null && at - last > longestStep)) {
      if (current.length > 0) result.push(current);
      current = [];
    }
    if (value !== null) current.push({ at, value });
    last = at;
  }
  if (current.length > 0) result.push(current);
  return result;
}

const clock = (at: number): string =>
  new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export function LineChart({ title, points, from, to, maximum, ticks, format, longestStep }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(480);
  const [picked, setPicked] = useState<number | null>(null);

  useLayoutEffect(() => {
    const element = box.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.max(entry.contentRect.width, 160));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const x = (at: number) => LEFT + ((at - from) / (to - from)) * (width - LEFT - RIGHT);
  const y = (value: number) =>
    TOP + (1 - Math.min(value / maximum, 1)) * (HEIGHT - TOP - BOTTOM);
  const lines = segments(points, longestStep);
  const known = lines.flat();
  const latest = known.at(-1);
  const shown = picked === null ? undefined : known[Math.min(picked, known.length - 1)];

  function pick(event: PointerEvent<SVGSVGElement>) {
    const position = event.clientX - event.currentTarget.getBoundingClientRect().left;
    let best = 0;
    known.forEach((point, index) => {
      if (Math.abs(x(point.at) - position) < Math.abs(x(known[best]!.at) - position)) best = index;
    });
    setPicked(known.length > 0 ? best : null);
  }
  function step(event: KeyboardEvent) {
    const change = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (change === undefined || known.length === 0) return;
    event.preventDefault();
    setPicked((index) =>
      Math.min(Math.max((index ?? known.length - 1) + change, 0), known.length - 1),
    );
  }

  return (
    <figure className="line-chart">
      <figcaption>
        {title} <strong>{latest ? format(latest.value) : "Not reported"}</strong>
      </figcaption>
      <div ref={box} className="plot">
        <svg
          width={width}
          height={HEIGHT}
          role="img"
          tabIndex={0}
          aria-label={`${title} over the last hour${latest ? `, now ${format(latest.value)}` : ""}`}
          onPointerMove={pick}
          onPointerLeave={() => setPicked(null)}
          onFocus={() => setPicked(known.length > 0 ? known.length - 1 : null)}
          onBlur={() => setPicked(null)}
          onKeyDown={step}
        >
          {ticks.map((tick) => (
            <g key={tick}>
              <line className="grid" x1={LEFT} x2={width - RIGHT} y1={y(tick)} y2={y(tick)} />
              <text x={LEFT - 6} y={y(tick)} dy="0.32em" textAnchor="end">
                {format(tick)}
              </text>
            </g>
          ))}
          {[from, (from + to) / 2, to].map((at, index) => (
            <text
              key={at}
              x={x(at)}
              y={HEIGHT - 4}
              textAnchor={(["start", "middle", "end"] as const)[index]}
            >
              {clock(at)}
            </text>
          ))}
          {lines.map((line) => {
            const path = line.map(({ at, value }) => `${x(at)},${y(value)}`).join("L");
            const [first, last] = [line[0]!, line.at(-1)!];
            return (
              <g key={first.at}>
                <path className="area" d={`M${path}L${x(last.at)},${y(0)}L${x(first.at)},${y(0)}Z`} />
                {/* A lone point has no length, but its round ends make it a dot. */}
                <path className="line" d={`M${path}${line.length === 1 ? "h0.01" : ""}`} />
              </g>
            );
          })}
          {shown && (
            <>
              <line className="cross" x1={x(shown.at)} x2={x(shown.at)} y1={TOP} y2={y(0)} />
              <circle className="dot" cx={x(shown.at)} cy={y(shown.value)} r={5} />
            </>
          )}
        </svg>
        {shown && (
          <div
            className="tip"
            role="status"
            style={x(shown.at) > width / 2 ? { right: width - x(shown.at) + 10 } : { left: x(shown.at) + 10 }}
          >
            <strong>{format(shown.value)}</strong> {clock(shown.at)}
          </div>
        )}
      </div>
    </figure>
  );
}
