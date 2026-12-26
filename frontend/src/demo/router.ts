/** Which part of the demo answers which request. Every module lists its own, and the first match wins. */
import type { Json, Role } from "./world";

export type Query = Record<string, string | number | boolean | null | undefined>;
export type Req = { id: string; part: string; query: Query; body: Json };
export type Route = [method: "GET" | "POST" | "PATCH" | "DELETE", path: string, role: Role | null, answer: (r: Req) => unknown];

const compiled = new Map<string, RegExp>();
const pattern = (path: string) => {
  let re = compiled.get(path);
  if (!re) compiled.set(path, (re = new RegExp(`^${path.replace(/:\w+/g, "([^/]+)")}$`)));
  return re;
};

/** The route for a request, with the ids in its path: `:id` first, then `:part`. */
export function match(routes: Route[], method: string, path: string): { route: Route; id: string; part: string } | null {
  for (const route of routes) {
    const m = route[0] === method ? path.match(pattern(route[1])) : null;
    if (m) return { route, id: decodeURIComponent(m[1] ?? ""), part: decodeURIComponent(m[2] ?? "") };
  }
  return null;
}
