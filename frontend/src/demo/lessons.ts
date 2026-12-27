/** What people have taught an agent: in its instructions from its next turn on (backend/oryn/api/routes/lessons.py). */
import type { S } from "@/api/client";
import { agent } from "./agents";
import type { Req, Route } from "./router";
import { DemoError, audit, db, me, newestFirst, now, rank, uuid, type Lesson } from "./world";

const MAX_LESSONS = 30;
const MAX_CHARS = 500;

export const lessonsOf = (key: string): Lesson[] => newestFirst(db.lessons.all().filter((l) => l.agent_key === key));
/** A copy of an agent knows what the original was taught, and still says who taught it. */
export const copyLessons = (from: string, to: string) => lessonsOf(from).forEach((l) => db.lessons.put({ ...l, id: uuid(), agent_key: to }));

const mayChange = (l: Lesson) => rank(me().role) >= rank("admin") || (rank(me().role) >= rank("operator") && l.created_by === me().id);
const out = (l: Lesson): S["LessonOut"] => ({ id: l.id, content: l.content, created_by_name: db.members.get(l.created_by)?.name ?? null, created_at: l.created_at, source_run_id: l.source_run_id, can_change: mayChange(l) });

function mine({ id, part }: Req): Lesson {
  const l = lessonsOf(agent(id).key).find((x) => x.id === part);
  if (!l) throw new DemoError(404, "lesson not found");
  if (!mayChange(l)) throw new DemoError(403, "only an admin or the person who taught it can change this");
  return l;
}
/** A lesson is one line of the agent's instructions. */
function line(content: unknown): string {
  const text = String(content ?? "").trim().replace(/\s+/g, " ");
  if (!text) throw new DemoError(422, "write what it should remember");
  if (text.length > MAX_CHARS) throw new DemoError(422, `keep it to ${MAX_CHARS} characters`);
  return text;
}

function teach({ id, body }: Req): S["LessonOut"] {
  const a = agent(id);
  const content = line(body.content);
  const known = lessonsOf(a.key);
  const same = known.find((l) => l.content === content);
  if (same) return out(same);
  if (known.length >= MAX_LESSONS) throw new DemoError(409, `${a.name} already has ${MAX_LESSONS} lessons, the most it can keep in mind. Remove or combine some first.`);
  const l = db.lessons.put({ id: uuid(), agent_key: a.key, content, created_by: me().id, created_at: now(), source_run_id: (body.source_run_id as string) ?? null });
  audit("agent.taught", "agent", id, null, { lesson: content });
  return out(l);
}

function reword(r: Req): S["LessonOut"] {
  const l = mine(r);
  const content = line(r.body.content);
  audit("agent.lesson_changed", "agent", r.id, { lesson: l.content }, { lesson: content });
  return out(db.lessons.put({ ...l, content }));
}

function unteach(r: Req) {
  const l = mine(r);
  db.lessons.remove(l.id);
  audit("agent.lesson_removed", "agent", r.id, { lesson: l.content });
}

export const lessonRoutes: Route[] = [
  ["GET", "/api/agents/:id/lessons", null, (r) => lessonsOf(agent(r.id).key).map(out)],
  ["POST", "/api/agents/:id/lessons", "operator", teach],
  ["PATCH", "/api/agents/:id/lessons/:part", "operator", reword],
  ["DELETE", "/api/agents/:id/lessons/:part", "operator", unteach],
];
