import { commandLine, describeEvent, duration, gigabytes, plainLog, whyWaiting } from "./format";
import type { JobSummary, QueuedJobResponse, RejectionResponse } from "./types";

const names = new Map([
  ["GPU-a", "GPU 0"],
  ["GPU-b", "GPU 1"],
]);

test.each([
  [0, "0 s"],
  [0.6, "1 s"],
  [59.6, "1 min"],
  [245, "4 min 5 s"],
  [3600, "1 h"],
  [7385, "2 h 3 min"],
  [90000, "1 d 1 h"],
])("duration %s", (seconds, expected) => expect(duration(seconds)).toBe(expected));

test("gigabytes", () => {
  expect([512, 1024, 12800, 819200].map(gigabytes)).toEqual(["0.5 GB", "1 GB", "12.5 GB", "800 GB"]);
});

test("commands are quoted so that they can be copied", () => {
  expect(commandLine(["python", "a.py", "", "it's here", "--n=1"])).toBe(
    `python a.py '' 'it'"'"'s here' --n=1`,
  );
});

test("logs lose colours and redrawn lines, and nothing else", () => {
  expect(plainLog("\u001b[31mred\u001b[0m\r\n 1%\r 50%\r100%\ndone")).toBe("red\n100%\ndone");
  expect(plainLog(" 1%\r 2%\r")).toBe(" 2%"); // Still being redrawn.
  expect(plainLog("a[0] <b>&\n\n")).toBe("a[0] <b>&\n\n");
});

const refused = (gpu: string, code: string, more: Partial<RejectionResponse> = {}) => ({
  gpu,
  code,
  required_mb: null,
  available_mb: null,
  usable_mb: null,
  ...more,
});
const waiting = (reason: string | null, gpus: RejectionResponse[] = []): QueuedJobResponse => ({
  job: {} as JobSummary,
  required_memory_mb: 8192,
  exclusive: false,
  priority_raised_by: 0,
  reason,
  gpus,
});

test("reasons for waiting", () => {
  expect(whyWaiting(waiting(null), names)).toBe("Starting next");
  expect(whyWaiting(waiting("TELEMETRY_STALE"), names)).toBe("GPU readings have stopped arriving");
  const full = refused("GPU-a", "INSUFFICIENT_MEMORY", { available_mb: 2048 });
  expect(whyWaiting(waiting("NO_ELIGIBLE_GPU", [full, refused("GPU-b", "DISABLED")]), names)).toBe(
    "GPU 0 has 2 GB to give; GPU 1 is turned off for new jobs",
  );
  const small = [22528, 6656].map((usable_mb) => refused("GPU-a", "EXCEEDS_CAPACITY", { usable_mb }));
  expect(whyWaiting(waiting("NO_ELIGIBLE_GPU", small), names)).toBe(
    "Can never start: the most any GPU can give is 22 GB",
  );
  const many = Array.from({ length: 5 }, () => refused("index 7", "NOT_DETECTED"));
  expect(whyWaiting(waiting("NO_ELIGIBLE_GPU", many), names)).toMatch(/^Index 7 .*; and 2 more$/);
});

test("events", () => {
  const event = (event_type: string, payload = {}) =>
    describeEvent({ sequence: 1, event_type, payload, created_at: "2026-01-01T00:00:00Z" }, names);
  expect(event("resource.reserved", { gpu_uuid: "GPU-b", reserved_memory_mb: 2048 })).toBe(
    "Reserved 2 GB on GPU 1",
  );
  expect(event("resource.reserved", { gpu_uuid: "GPU-x", reserved_memory_mb: null })).toBe(
    "Reserved all of GPU-x",
  );
  expect(event("job.failed", { exit_code: 1 })).toBe("Failed with exit code 1");
  expect(event("job.retry_scheduled", { delay_seconds: 20 })).toBe(
    "Will be tried again after 20 s",
  );
  expect(event("something.new")).toBe("something.new");
});
