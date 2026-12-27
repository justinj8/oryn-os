/** The workflows' condition language (backend/oryn/workflows/conditions.py): `path op literal`, joined with and / or. */
import type { Json } from "./world";

const TOKEN = /\s*(?:(-?\d+(?:\.\d+)?)|('[^']*'|"[^"]*")|(==|!=|>=|<=|>|<)|([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*))/y;
export type Cmp = { path: string; op: string | null; value: unknown };

export function parse(expr: string): Cmp[][] {
  const text = expr.trimEnd();
  const words: string[] = [];
  TOKEN.lastIndex = 0;
  while (TOKEN.lastIndex < text.length) {
    const at = TOKEN.lastIndex;
    const m = TOKEN.exec(text);
    if (!m) throw new Error(`unexpected input at position ${at}: '${text.slice(at, at + 12)}'`);
    words.push(m[1] ?? m[2] ?? m[3] ?? m[4]);
  }
  if (!words.length) throw new Error("empty condition");
  const groups: Cmp[][] = [[]];
  for (let i = 0; ; i++) {
    const path = words[i];
    if (!path || !/^[A-Za-z_]/.test(path) || ["and", "or", "true", "false", "null"].includes(path)) throw new Error("expected a field path like blackboard.qualified");
    const c: Cmp = { path, op: null, value: null };
    if (/^[=!<>]/.test(words[i + 1] ?? "")) {
      c.op = words[i + 1];
      if (words[i + 2] === undefined) throw new Error(`missing value after ${c.op}`);
      c.value = literal(words[i + 2]);
      i += 2;
    }
    groups[groups.length - 1].push(c);
    const joiner = words[++i];
    if (joiner === undefined) return groups;
    if (joiner === "or") groups.push([]);
    else if (joiner !== "and") throw new Error(`expected 'and' or 'or', got '${joiner}'`);
    if (words[i + 1] === undefined) throw new Error(`dangling '${joiner}'`);
  }
}

function literal(word: string): unknown {
  if (/^-?\d/.test(word)) return Number(word);
  if (/^['"]/.test(word)) return word.slice(1, -1);
  if (word === "true" || word === "false") return word === "true";
  if (word === "null") return null;
  throw new Error(`expected a literal, got '${word}'`);
}

export const valueAt = (scope: Json, path: string) => path.split(".").reduce<unknown>((v, k) => (v && typeof v === "object" ? ((v as Json)[k] ?? null) : null), scope);
const num = (v: unknown) => (typeof v === "boolean" || v === null || v === "" ? NaN : Number(v));

export function holds(c: Cmp, scope: Json): boolean {
  const left = valueAt(scope, c.path);
  if (c.op === null) return !!left;
  const [a, b] = [num(left), num(c.value)];
  const numbers = !Number.isNaN(a) && !Number.isNaN(b);
  if (c.op === "==") return numbers ? a === b : left === c.value;
  if (c.op === "!=") return numbers ? a !== b : left !== c.value;
  if (!numbers) return false;
  return c.op === ">" ? a > b : c.op === ">=" ? a >= b : c.op === "<" ? a < b : a <= b;
}

export const evaluate = (expr: string, scope: Json) => parse(expr).some((all) => all.every((c) => holds(c, scope)));
