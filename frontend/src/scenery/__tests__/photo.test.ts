import { cropFor } from "@/scenery/PhotoControls";
import { fitWithin, MAX_EDGE, refuse } from "@/scenery/photo";

test("a large picture shrinks to fit, keeping its shape", () => {
  expect(fitWithin(5000, 3000)).toEqual({ width: MAX_EDGE, height: 1536 });
  expect(fitWithin(3024, 4032)).toEqual({ width: 1920, height: MAX_EDGE });
});

test("a small picture is never enlarged", () => {
  expect(fitWithin(800, 600)).toEqual({ width: 800, height: 600 });
});

test("the crop matches how the window covers the picture around the chosen point", () => {
  // A wide picture in a tall phone window: full height, a slice of the width.
  const wide = { width: 2000, height: 1000 };
  const phone = cropFor(wide, 0.5, { x: 100, y: 50 });
  expect(phone.width).toBeCloseTo(0.25);
  expect(phone.height).toBe(1);
  expect(phone.left).toBeCloseTo(0.75); // pushed to the right edge
  // A tall picture in a wide window: full width, a band of the height, centred.
  const band = cropFor({ width: 1000, height: 2000 }, 2, { x: 50, y: 50 });
  expect(band).toEqual({ left: 0, top: 0.375, width: 1, height: 0.25 });
});

test("only images under the size limit are tried", () => {
  expect(refuse(new File(["hi"], "notes.txt", { type: "text/plain" }))).toMatch(/isn't an image/);
  const huge = new File(["x"], "big.jpg", { type: "image/jpeg" });
  Object.defineProperty(huge, "size", { value: 60 * 1024 * 1024 });
  expect(refuse(huge)).toMatch(/60 MB/);
  expect(refuse(new File(["x"], "ok.png", { type: "image/png" }))).toBeNull();
});
