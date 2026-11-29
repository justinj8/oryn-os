import { demoRequest } from "@/demo/server";

test("the hosted demo's calendar shows the recorded bookings", async () => {
  const start = new Date(Date.now() - 14 * 86_400_000).toISOString();
  const end = new Date(Date.now() + 14 * 86_400_000).toISOString();
  const out = (await demoRequest("GET", "/api/calendar", { start, end, layers: "bookings" })) as { items: { kind: string }[] };
  expect(out.items.length).toBeGreaterThan(0);
  expect(out.items.every((i) => i.kind === "booking" || i.kind === "block")).toBe(true);
});

test("recorded bookings keep their time of day", async () => {
  const start = new Date(Date.now() - 31 * 86_400_000).toISOString();
  const end = new Date(Date.now() + 31 * 86_400_000).toISOString();
  const out = (await demoRequest("GET", "/api/calendar", { start, end, layers: "bookings" })) as { items: { kind: string; starts_at: string }[] };
  const minutes = out.items.filter((i) => i.kind === "booking").map((i) => new Date(i.starts_at).getUTCMinutes());
  expect(minutes.length).toBeGreaterThan(0);
  expect(minutes.every((m) => m === 0 || m === 30)).toBe(true);
});
