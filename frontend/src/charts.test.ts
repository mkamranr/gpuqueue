import { axisMaximum, successRate } from "./History";
import { segments } from "./LineChart";
import { rulerTicks } from "./MemoryMap";
import { parseRoute } from "./router";

test("lines break at missing values and at long silences", () => {
  const points = [
    { at: 0, value: 1 },
    { at: 10, value: 2 },
    { at: 20, value: null },
    { at: 30, value: 0 },
    { at: 90, value: 4 },
  ];
  expect(segments(points, 30).map((line) => line.map((point) => point.value))).toEqual([
    [1, 2],
    [0],
    [4],
  ]);
  expect(segments([], 30)).toEqual([]);
});

test("rulers have round steps", () => {
  expect(rulerTicks(24 * 1024)).toEqual([0, 4, 8, 12, 16, 20, 24]);
  expect(rulerTicks(8 * 1024)).toHaveLength(9);
  expect(rulerTicks(97_887)).toEqual([0, 16, 32, 48, 64, 80]);
});

test("axes end at or above the largest value, in whole steps", () => {
  expect([1, 4, 5, 13, 21, 4001].map(axisMaximum)).toEqual([4, 4, 8, 20, 40, 8000]);
});

test("cancelled jobs do not count as failures", () => {
  const day = (outcomes: Record<string, number>) => ({ date: "2026-01-01", outcomes });
  expect(successRate([day({ COMPLETED: 3, CANCELLED: 9 }), day({ FAILED: 1 })])).toBe(0.75);
  expect(successRate([day({ CANCELLED: 1 })])).toBeNull();
});

test("addresses", () => {
  expect(parseRoute("").page).toBe("overview");
  expect(parseRoute("#/jobs?show=waiting").query.get("show")).toBe("waiting");
  expect(parseRoute("#/jobs/a%2Fb")).toMatchObject({ page: "job", id: "a/b" });
  expect(parseRoute("#/jobs/%").id).toBe("%");
  expect(parseRoute("#/nowhere").page).toBe("unknown");
});
