import { dayIn } from "@/lib/format";

const day = (at: string, zone: string) => dayIn(new Date(at), zone).map((d) => d.toISOString().slice(0, 16));

test.each([
  ["an ordinary day", "2026-07-15T18:00Z", "America/New_York", "2026-07-15T04:00", "2026-07-16T04:00"],
  ["the evening before, further west", "2026-07-15T03:00Z", "America/New_York", "2026-07-14T04:00", "2026-07-15T04:00"],
  ["the day the clocks go forward has 23 hours", "2026-03-08T18:00Z", "America/New_York", "2026-03-08T05:00", "2026-03-09T04:00"],
  ["the day they go back has 25", "2026-11-01T18:00Z", "America/New_York", "2026-11-01T04:00", "2026-11-02T05:00"],
  ["a day that starts at one, because midnight was skipped", "2026-04-24T12:00Z", "Africa/Cairo", "2026-04-23T22:00", "2026-04-24T21:00"],
  ["the last day of the year", "2026-12-31T20:00Z", "Asia/Tokyo", "2026-12-31T15:00", "2027-01-01T15:00"],
])("a day where the business is runs from its midnight to the next: %s", (_, at, zone, start, end) => {
  expect(day(at, zone)).toEqual([start, end]);
});
