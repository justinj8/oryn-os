import { choice } from "../scripts";

// The same sentences as backend/tests/llm/test_replay.py: the demo picks the time the real system would.
test.each([
  ["The first one works", 0],
  ["the second one", 1],
  ["The third one, please", 2],
  ["yes, the 2nd", 1],
  ["2", 1],
  ["Option 3 please", 2],
  ["I'll take two", 1],
  ["One.", 0],
  ["That works", 0],
  ["Tuesday at 1 would be better", null],
  ["2pm would be better", null],
  ["the 10:30 one", null],
  ["One of my colleagues will be there", null],
])("%s", (said, picked) => {
  expect(choice(said)).toBe(picked);
});
