import type { S } from "@/api/client";
import { humanize } from "@/lib/format";

export type Example = Record<string, unknown>;
export type ExampleField = S["ExampleField"];

const isInside = (v: unknown): v is Example => typeof v === "object" && v !== null && !Array.isArray(v);

/** What's at "customer.vip". */
export const valueAt = (example: Example, path: string) => path.split(".").reduce<unknown>((v, key) => (isInside(v) ? v[key] : undefined), example);

/** The example with one thing changed; an empty value takes the thing out, as if it never came in. */
export function withValue(example: Example, path: string, value: unknown): Example {
  const [key, ...rest] = path.split(".");
  const next = { ...example };
  if (rest.length) next[key] = withValue(isInside(next[key]) ? next[key] : {}, rest.join("."), value);
  else if (value === undefined || value === "") delete next[key];
  else next[key] = value;
  return next;
}

function kindOf(v: unknown): ExampleField["kind"] | null {
  if (typeof v === "boolean") return "yes_no";
  if (typeof v === "number") return "number";
  if (typeof v === "string") return v.length > 80 || v.includes("\n") ? "long_text" : "text";
  return null;
}

/** The form's fields, plus any the example has that the form doesn't know (a past event can hold anything). */
export function fieldsOf(example: Example, known: ExampleField[]): ExampleField[] {
  const paths = new Set(known.map((f) => f.path));
  const more: ExampleField[] = [];
  const look = (inside: Example, prefix: string) => {
    for (const [key, v] of Object.entries(inside)) {
      const path = prefix + key;
      const kind = kindOf(v);
      if (isInside(v)) look(v, `${path}.`);
      else if (kind && !key.includes(".") && !paths.has(path)) more.push({ path, kind, label: humanize(path.replaceAll(".", " ")) });
    }
  };
  look(example, "");
  return [...known, ...more];
}

/** What was typed as JSON, or null while it isn't an object. */
export function parseExample(text: string): Example | null {
  try {
    const v: unknown = JSON.parse(text);
    return isInside(v) ? v : null;
  } catch {
    return null;
  }
}
