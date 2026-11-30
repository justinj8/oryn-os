import { PRESETS } from "@/lib/presets";

const needOf = (id: string, slug: string | undefined) => PRESETS.find((p) => p.id === id)!.payload(slug).need;

test("lead presets ask an HVAC workspace for HVAC work", () => {
  expect(needOf("lead-discount", "northwind")).toBe("heat pump install");
  expect(needOf("lead-small", "northwind")).toBe("AC tune-up");
});

test("lead presets ask a dental workspace for dental work", () => {
  expect(needOf("lead-discount", "brightsmile")).toBe("invisalign consult");
  expect(needOf("lead-small", "brightsmile")).toBe("new patient cleaning");
});

test("any other workspace gets generic lead needs", () => {
  for (const slug of ["acme", undefined]) {
    expect(needOf("lead-discount", slug)).toBe("ongoing service plan");
    expect(needOf("lead-small", slug)).toBe("price quote");
  }
});
