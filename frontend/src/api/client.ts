import type { components } from "./schema";

export type S = components["schemas"];

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : describe(detail) ?? `Request failed (${status})`);
  }
}

function describe(detail: unknown): string | null {
  if (detail && typeof detail === "object" && "message" in detail && typeof (detail as { message: unknown }).message === "string") {
    return (detail as { message: string }).message;
  }
  if (detail && typeof detail === "object" && "errors" in detail && Array.isArray((detail as { errors: unknown[] }).errors)) {
    return (detail as { errors: string[] }).errors.join("; ");
  }
  if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join("; ");
  return null;
}

type Auth = { token: string | null; tenantId: string | null };
const auth: Auth = { token: null, tenantId: null };
let onUnauthorized: (() => void) | null = null;

export function setAuth(next: Partial<Auth>) {
  Object.assign(auth, next);
}
export function getAuth(): Auth {
  return { ...auth };
}
export function setUnauthorizedHandler(fn: (() => void) | null) {
  onUnauthorized = fn;
}

type Query = Record<string, string | number | boolean | null | undefined>;

/** The hosted build has no backend: requests are answered in the browser from a recording (src/demo). */
export const DEMO = import.meta.env.VITE_DEMO === "1";

async function demo<T>(method: string, path: string, query?: Query, body?: unknown): Promise<T> {
  const { demoRequest, DemoError } = await import("@/demo/server");
  try {
    return (await demoRequest(method, path, query, body)) as T;
  } catch (e) {
    if (e instanceof DemoError) {
      if (e.status === 401 && auth.token) onUnauthorized?.();
      throw new ApiError(e.status, e.detail);
    }
    throw e;
  }
}

const UNREACHABLE = "The server couldn't be reached. Check your connection and try again.";

/** A body that isn't JSON came from something in between (a proxy's error page) or from a server that broke. */
function parse(res: Response, text: string): unknown {
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    const broke = res.status === 500;
    throw new ApiError(res.ok ? 502 : res.status, broke ? "Something went wrong on the server. Try again in a moment." : UNREACHABLE);
  }
}

async function request<T>(method: string, path: string, opts: { query?: Query; body?: unknown; headers?: Record<string, string> } = {}): Promise<T> {
  if (DEMO) return demo<T>(method, path, opts.query, opts.body);
  const qs = opts.query
    ? "?" +
      new URLSearchParams(
        Object.entries(opts.query)
          .filter(([, v]) => v !== undefined && v !== null && v !== "")
          .map(([k, v]) => [k, String(v)]),
      ).toString()
    : "";
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  const sentAs = auth.token;
  if (sentAs) headers.Authorization = `Bearer ${sentAs}`;
  if (auth.tenantId) headers["X-Tenant-Id"] = auth.tenantId;
  const res = await fetch(path + (qs === "?" ? "" : qs), {
    method,
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  }).catch(() => {
    throw new ApiError(0, UNREACHABLE);
  });
  if (res.status === 204) return undefined as T;
  // A refused token only ends the session if it is still the one in use: a new password replaces it while requests are out.
  if (res.status === 401 && sentAs && sentAs === auth.token) onUnauthorized?.();
  const data = parse(res, await res.text()) as { detail?: unknown } | undefined;
  if (!res.ok) {
    throw new ApiError(res.status, data?.detail ?? data);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string, query?: Query) => request<T>("GET", path, { query }),
  post: <T>(path: string, body?: unknown, headers?: Record<string, string>) => request<T>("POST", path, { body: body ?? {}, headers }),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, { body }),
  del: <T = void>(path: string) => request<T>("DELETE", path),
};
