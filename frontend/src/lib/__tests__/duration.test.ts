import { duration } from "@/lib/format";

test.each([
  [0.2, "200ms"],
  [9.96, "10s"],
  [59.7, "1m 0s"],
  [119.6, "2m 0s"],
  [125, "2m 5s"],
  [3599.8, "1h 0m"],
])("%s seconds reads %s", (seconds, said) => {
  expect(duration(seconds)).toBe(said);
});
