/** Keeps the demo in step with the app: a screen that asks for something new needs an answer here too. */
import { answeredBy } from "@/demo/server";
import openapi from "../../../openapi.json";

const sources = import.meta.glob<string>(["/src/**/*.{ts,tsx}", "!/src/**/__tests__/**", "!/src/demo/**", "!/src/test/**", "!/src/api/schema.d.ts"], { query: "?raw", import: "default", eager: true });
const verbs = { get: "GET", post: "POST", patch: "PATCH", del: "DELETE" } as const;
/** "/api/runs/${id}?x=1" → "/api/runs/x": what is filled in while running can be anything. */
const plain = (path: string) => path.replace(/\$\{(?:[^{}]|\{[^{}]*\})*\}/g, "x").split("?")[0];

const calls = Object.entries(sources).flatMap(([file, code]) => {
  const direct = [...code.matchAll(/\bapi\s*\.(get|post|patch|del)\b(?:<(?:[^<>]|<[^<>]*>)*>)?\(\s*(["'`])(\/(?:api|v1)\/.*?)\2/g)].map((m) => ({ file, methods: [verbs[m[1] as keyof typeof verbs]], path: plain(m[3]) }));
  const seen = new Set(direct.map((c) => c.path));
  // Paths kept in a variable first: some method has to answer.
  const others = [...code.matchAll(/(["'`])(\/api\/.*?)\1/g)].map((m) => plain(m[2])).filter((path) => !seen.has(path));
  return [...direct, ...others.map((path) => ({ file, methods: Object.values(verbs), path }))];
});

const inApi = (methods: string[], path: string) =>
  Object.entries(openapi.paths).some(([p, ops]) => new RegExp(`^${p.replace(/\{[^}]+\}/g, "[^/]+")}$`).test(path) && methods.some((m) => m.toLowerCase() in ops));

/** Only the real system has these: the browser's own event stream, which the demo replaces (hooks/useLiveEvents.ts). */
const NOT_IN_DEMO = ["/api/events/stream"];

test("the app's requests are found in its source", () => {
  expect(calls.length).toBeGreaterThan(80);
  expect(calls).toContainEqual({ file: "/src/pages/settings/People.tsx", methods: ["DELETE"], path: "/api/members/x" });
});

/** A path of its own needs a route of its own: "/api/workflows/examples" isn't the workflow called "examples". */
const isAnswered = (method: string, path: string) => {
  const route = answeredBy(method, path);
  return !!route && (!(path in openapi.paths) || route === path);
};

test("every request a screen can send is answered by the demo", () => {
  const missing = calls.filter((c) => inApi(c.methods, c.path) && !NOT_IN_DEMO.includes(c.path) && !c.methods.some((m) => isAnswered(m, c.path)));
  expect(missing).toEqual([]);
});
