import { usePolled } from "./api";
import { gpuLabel } from "./format";
import { LineChart, type Point } from "./LineChart";
import { rulerTicks } from "./MemoryMap";
import { Pending } from "./parts";
import type { GPUHistoryResponse, GPUHistorySample, GPUResponse } from "./types";

const HOUR = 3600_000;

/** One pair of small charts for each GPU, all on the same scales. */
export function LastHour({ gpus }: { gpus: GPUResponse[] }) {
  const history = usePolled<GPUHistoryResponse>("/gpus/history", 10_000);
  if (!history.data) return <Pending error={history.error} />;
  const { items, sample_interval_seconds } = history.data;
  const most = Math.max(...gpus.map((gpu) => gpu.total_memory_mb));
  const steps = rulerTicks(most).map((gb) => gb * 1024);
  const middle = steps[Math.floor(steps.length / 2)] ?? 0;
  const newest = Math.max(
    Date.now(),
    ...items.flatMap((item) => item.samples.slice(-1).map((sample) => Date.parse(sample.sampled_at))),
  );
  const shared = {
    from: newest - HOUR,
    to: newest,
    longestStep: sample_interval_seconds * 3000,
  };

  return (
    <section>
      <h2>Last hour</h2>
      <div className="hours">
        {gpus.map((gpu) => {
          const samples = items.find((item) => item.uuid === gpu.uuid)?.samples ?? [];
          const series = (field: "used_memory_mb" | "gpu_utilization_percent"): Point[] =>
            samples.map((sample: GPUHistorySample) => ({
              at: Date.parse(sample.sampled_at),
              value: sample[field],
            }));
          return (
            <div className="hour" key={gpu.uuid}>
              <strong>{gpuLabel(gpu)}</strong>
              <LineChart
                {...shared}
                title="Memory in use"
                points={series("used_memory_mb")}
                maximum={most}
                ticks={[...new Set([0, middle, steps.at(-1) ?? 0])]}
                format={(mb) => `${Number((mb / 1024).toFixed(1))} GB`}
              />
              <LineChart
                {...shared}
                title="Load"
                points={series("gpu_utilization_percent")}
                maximum={100}
                ticks={[0, 50, 100]}
                format={(value) => `${value}%`}
              />
            </div>
          );
        })}
      </div>
      <p className="quiet">Kept in memory, so restarting the daemon clears it.</p>
    </section>
  );
}
