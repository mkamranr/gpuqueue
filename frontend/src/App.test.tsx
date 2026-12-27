import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";

const KEY = "secret-key";
type Answer = unknown | ((url: URL) => unknown);
let routes: Record<string, Answer>;
let calls: { method: string; path: string }[];
let accepted: string | null;
let down: boolean;

const job = {
  id: "job-1",
  name: "train",
  group: null,
  status: "RUNNING",
  priority: "normal",
  progress_percent: 40,
  progress_message: "epoch 4",
  error_message: null,
  created_at: "2026-01-01T12:00:00Z",
  started_at: "2026-01-01T12:00:05Z",
  finished_at: null,
  retry_at: null,
  submitted_by: "alice",
  command: ["python", "train.py"],
  working_dir: "/work",
  resources: { gpu: "auto", gpu_count: 1, vram_gb: 8, exclusive: false, placement: "any", worker: "local" },
  execution: { timeout_seconds: 3600, retries: 0, pausable: false },
  environment_variables: [],
  latest_attempt: {
    id: "a",
    attempt_number: 1,
    worker: null,
    gpu_uuids: ["GPU-a"],
    pid: 1,
    exit_code: null,
    started_at: "2026-01-01T12:00:05Z",
    finished_at: null,
  },
  peak_memory_mb: null,
};
const gpu = {
  uuid: "GPU-a",
  worker: null,
  index: 0,
  name: "Test GPU",
  total_memory_mb: 24576,
  enabled: true,
  reservations: { count: 1, declared_memory_mb: 8192, exclusive: false },
  telemetry: {
    status: "ok",
    detail: null,
    metrics: {
      used_memory_mb: 6144,
      free_memory_mb: 18432,
      gpu_utilization_percent: null,
      temperature_celsius: 50,
      power_watts: null,
    },
  },
};

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "";
  window.scrollTo = () => {};
  calls = [];
  accepted = KEY;
  down = false;
  routes = {
    "GET /identity": { name: "main", role: "admin" },
    "GET /health": {
      version: "1",
      components: { database: { status: "ok" }, gpu_backend: { status: "ok", detail: null } },
    },
    "GET /gpus": { items: [gpu] },
    "GET /workers": { items: [] },
    "GET /gpus/history": { sample_interval_seconds: 10, items: [{ uuid: "GPU-a", samples: [] }] },
    "GET /system/info": { version: "1", job_limits: { gpu_safety_margin_gb: 1.5 } },
    "GET /queue": {
      assigned: [{ job, gpu_uuid: "GPU-a", reserved_memory_mb: 8192, exclusive: false }],
      waiting: [],
      waiting_total: 0,
      retrying: [],
      paused: [],
      hold: null,
    },
    "GET /jobs/job-1": job,
    "GET /jobs/job-1/events": { items: [], pagination: { total: 0, limit: 500, offset: 0 } },
    "GET /jobs/job-1/logs": { attempt: 1, text: "", offset: 0, next_offset: 0, end_offset: 0 },
  };
  vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
    if (down) throw new TypeError("refused");
    const url = new URL(input, "http://localhost");
    const path = url.pathname.replace("/api/v1", "");
    calls.push({ method: init.method!, path });
    const given = (init.headers as Record<string, string>).Authorization;
    if (path !== "/health" && accepted !== null && given !== `Bearer ${accepted}`) {
      return Response.json({ error: { message: "No." } }, { status: 401 });
    }
    const answer = routes[`${init.method} ${path}`];
    if (answer === undefined) return Response.json({ error: { message: "Gone." } }, { status: 404 });
    if (answer instanceof Response) return answer.clone();
    return Response.json(typeof answer === "function" ? answer(url) : answer);
  });
});
afterEach(() => vi.unstubAllGlobals());

async function signedIn(hash = "") {
  sessionStorage.setItem("gpuqueue.api_key", KEY);
  window.location.hash = hash;
  render(<App />);
  await screen.findByRole("navigation", { name: "Main" });
}

describe("signing in", () => {
  test("a wrong key is refused and not kept", async () => {
    render(<App />);
    await userEvent.type(await screen.findByLabelText("API key"), "wrong{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("does not accept this key");
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });

  test.each([false, true])("the right key opens the page, remembered: %s", async (remember) => {
    render(<App />);
    await userEvent.type(await screen.findByLabelText("API key"), KEY);
    if (remember) await userEvent.click(screen.getByLabelText(/Stay signed in/));
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("8 GB of 24 GB reserved")).toBeVisible();
    expect([sessionStorage.length, localStorage.length]).toEqual(remember ? [0, 1] : [1, 0]);
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.getByLabelText("API key")).toBeVisible();
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });

  test("no key is asked for when the daemon wants none", async () => {
    accepted = null;
    render(<App />);
    expect(await screen.findByText("8 GB of 24 GB reserved")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  });

  test("a key that stops working is dropped", async () => {
    await signedIn();
    accepted = "another";
    window.location.hash = "#/jobs";
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer accepts");
    expect(sessionStorage.length).toBe(0);
  });
});

test("unknown values are left out, not shown as zero", async () => {
  await signedIn();
  expect(await screen.findByText(/6 GB in use/)).toHaveTextContent("6 GB in use. 50 °C.");
  expect(screen.queryByText(/% load/)).toBeNull();
});

test("turning a GPU off", async () => {
  routes["POST /gpus/GPU-a/disable"] = () => {
    routes["GET /gpus"] = { items: [{ ...gpu, enabled: false }] };
    return {};
  };
  await signedIn();
  await userEvent.click(await screen.findByRole("button", { name: "Turn off for new jobs" }));
  expect(await screen.findByRole("button", { name: "Turn on for new jobs" })).toBeVisible();
});

test("stopping a job needs a second click", async () => {
  routes["POST /jobs/job-1/cancel"] = () => {
    routes["GET /jobs/job-1"] = { ...job, status: "CANCELLING" };
    return {};
  };
  await signedIn("#/jobs/job-1");
  const stops = () => calls.filter((call) => call.method === "POST").length;
  await userEvent.click(await screen.findByRole("button", { name: "Stop job" }));
  expect(stops()).toBe(0);
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  await userEvent.click(screen.getByRole("button", { name: "Stop job" }));
  await userEvent.click(screen.getByRole("button", { name: "Stop job" }));
  expect(await screen.findByText("Stopping")).toBeVisible();
  expect(stops()).toBe(1);
  expect(screen.queryByRole("button", { name: "Stop job" })).toBeNull();
});

test("pausing is offered only where it can work, and can be undone", async () => {
  await signedIn("#/jobs/job-1");
  await screen.findByRole("button", { name: "Stop job" });
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();

  const now = (status: string) => {
    routes["GET /jobs/job-1"] = {
      ...job,
      status,
      execution: { ...job.execution, pausable: true },
      peak_memory_mb: 5120,
    };
    return {};
  };
  routes["POST /jobs/job-1/pause"] = () => now("PAUSING");
  routes["POST /jobs/job-1/resume"] = () => now("RUNNING");
  now("RUNNING");
  await userEvent.click(await screen.findByRole("button", { name: "Pause" }, { timeout: 4000 }));
  expect(await screen.findByText(/Waiting for it to save its work/)).toBeVisible();
  expect(screen.getByText("Most used").nextSibling).toHaveTextContent("5 GB");
  await userEvent.click(screen.getByRole("button", { name: "Do not pause" }));
  expect(await screen.findByRole("button", { name: "Pause" })).toBeVisible();
});

test("a job on several GPUs counts once, and kept GPUs say for whom", async () => {
  const other = { ...gpu, uuid: "GPU-b", index: 1 };
  const assigned = { job, gpu_uuid: "GPU-a", reserved_memory_mb: 8192, exclusive: false };
  routes["GET /gpus"] = { items: [gpu, other] };
  routes["GET /queue"] = {
    assigned: [assigned, { ...assigned, gpu_uuid: "GPU-b" }],
    waiting: [],
    waiting_total: 0,
    retrying: [],
    paused: [{ ...job, id: "job-2", name: "held", status: "PAUSED" }],
    hold: { job_id: "job-3", gpu_uuids: ["GPU-b"] },
  };
  await signedIn();
  expect(await screen.findByText(/^1 job running/)).toBeVisible();
  expect(screen.getAllByRole("link", { name: /^train/ })).toHaveLength(2);
  expect(screen.getByRole("link", { name: "held" }).parentElement).toHaveTextContent("held at 40%");
  const kept = screen.getAllByRole("link", { name: "a job that has waited long" });
  expect(kept.map((link) => link.getAttribute("href"))).toEqual(["#/jobs/job-3"]);
});

test("a refused change says why", async () => {
  routes["GET /jobs/job-1"] = { ...job, status: "FAILED", error_message: "Exit code 1." };
  routes["POST /jobs/job-1/retry"] = Response.json({ error: { message: "Not now." } }, { status: 409 });
  await signedIn("#/jobs/job-1");
  await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
});

test("output is followed without gaps, to its end", async () => {
  const output = "one\ntwo\nthree\n<img src=x onerror=alert(1)>\n";
  let written = 8;
  routes["GET /jobs/job-1/logs"] = (url: URL) => {
    const offset = Number(url.searchParams.get("offset") ?? 0);
    const text = output.slice(offset, Math.min(offset + 6, written)); // In small pieces.
    return { attempt: 1, text, offset, next_offset: offset + text.length, end_offset: written };
  };
  await signedIn("#/jobs/job-1");
  const log = within(await screen.findByRole("region", { name: "Output" }));
  await log.findByText(/one two/);
  written = output.length;
  routes["GET /jobs/job-1"] = { ...job, status: "COMPLETED" };
  await waitFor(() => expect(document.querySelector(".log pre")!.textContent).toBe(output), {
    timeout: 3000,
  });
  expect(document.querySelector("img")).toBeNull();
});

test("what is known stays when the daemon goes away", async () => {
  await signedIn();
  await screen.findByText("8 GB of 24 GB reserved");
  down = true;
  await act(async () => document.dispatchEvent(new Event("visibilitychange")));
  expect(await screen.findByRole("alert")).toHaveTextContent("may be out of date");
  expect(screen.getByText("8 GB of 24 GB reserved")).toBeVisible();
  down = false;
  await act(async () => document.dispatchEvent(new Event("visibilitychange")));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("a job that does not exist", async () => {
  await signedIn("#/jobs/nope");
  expect(await screen.findByText(/There is no job with this ID/)).toBeVisible();
});

describe("other machines", () => {
  const worker = (name: string, status: string, rest = {}) => ({
    name,
    status,
    enabled: true,
    detail: null,
    last_seen_at: null,
    ...rest,
  });

  test("GPUs are shown under their machine", async () => {
    routes["GET /gpus"] = { items: [gpu, { ...gpu, uuid: "GPU-b", worker: "box" }] };
    routes["GET /workers"] = {
      items: [
        worker("box", "offline", { last_seen_at: "2026-01-01T12:00:00Z" }),
        worker("later", "new"),
      ],
    };
    await signedIn();
    const box = await screen.findByRole("group", { name: "box" });
    expect(box).toHaveTextContent(/Not connected, last seen .*Its jobs may still be running/);
    expect(within(box).getByText("GPU 0")).toBeVisible();
    expect(screen.getByRole("group", { name: "This machine" })).toHaveTextContent("train");
    expect(screen.getByRole("group", { name: "later" })).toHaveTextContent("never connected");
    expect(await screen.findByText("GPU 0 on box")).toBeVisible();
  });

  test("a machine can be turned off", async () => {
    routes["GET /workers"] = { items: [worker("box", "online")] };
    routes["POST /workers/box/disable"] = worker("box", "online", { enabled: false });
    await signedIn();
    await userEvent.click(
      await screen.findByRole("button", { name: "Turn off machine for new jobs" }),
    );
    expect(calls).toContainEqual({ method: "POST", path: "/workers/box/disable" });
  });

  test("a job says where it may run and where it did", async () => {
    routes["GET /gpus"] = { items: [{ ...gpu, worker: "box" }] };
    routes["GET /jobs/job-1"] = { ...job, resources: { ...job.resources, worker: "any" } };
    await signedIn("#/jobs/job-1");
    expect(await screen.findByText("8 GB on any GPU, on any machine")).toBeVisible();
    expect(await screen.findByText("GPU 0 on box")).toBeVisible();
  });
});

describe("what a key allows", () => {
  const as = (name: string, role: string) => {
    routes["GET /identity"] = { name, role };
  };

  test("a viewer sees everything and changes nothing", async () => {
    as("screen", "viewer");
    routes["GET /workers"] = {
      items: [{ name: "box", status: "online", enabled: true, detail: null, last_seen_at: null }],
    };
    await signedIn();
    expect(await screen.findByText("8 GB of 24 GB reserved")).toBeVisible();
    expect(await screen.findByRole("group", { name: "box" })).toBeVisible();
    expect(screen.getByText("Signed in as screen")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Turn off/ })).toBeNull();
    await act(async () => {
      window.location.hash = "#/jobs/job-1";
    });
    expect(await screen.findByText('the key "alice"')).toBeVisible();
    expect(screen.queryByRole("button", { name: "Stop job" })).toBeNull();
  });

  test.each([
    ["alice", 1],
    ["bob", 0],
  ])("a submitter changes only their own jobs: %s", async (name, buttons) => {
    as(name, "submitter");
    await signedIn("#/jobs/job-1");
    await screen.findByText('the key "alice"');
    expect(screen.queryAllByRole("button", { name: "Stop job" })).toHaveLength(buttons);
  });

  test("a key for monitoring is explained", async () => {
    as("prometheus", "monitor");
    render(<App />);
    await userEvent.type(await screen.findByLabelText("API key"), `${KEY}{Enter}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("only for monitoring systems");
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });
});

test("a daemon with a problem is not said to be silent", async () => {
  await signedIn();
  await screen.findByText("8 GB of 24 GB reserved");
  routes["GET /health"] = Response.json({}, { status: 503 });
  await act(async () => document.dispatchEvent(new Event("visibilitychange")));
  expect(await screen.findByRole("alert")).toHaveTextContent("The daemon has a problem");
});
