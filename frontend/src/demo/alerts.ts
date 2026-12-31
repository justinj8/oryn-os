/** Which emails each person gets about waiting requests (backend/oryn/services/alerts.py). Here the choice is all there is. */
import type { S } from "@/api/client";
import type { Req, Route } from "./router";
import { DemoError, db, me, nowMs, rank } from "./world";

const WANTS: S["Wants"][] = ["reaches_me", "every", "never"];
const NO_EMAIL = "This demo runs in your browser, so nothing was sent. When you run Oryn OS yourself, this sends you a real email.";
const TEST_AGAIN_MS = 10_000;
const tested = new Map<string, number>();

const mine = (): S["AlertsOut"] => {
  const { id, email, role } = me();
  const kept = db.settings.get(`alerts:${id}`)?.requests as S["Wants"] | undefined;
  return { requests: kept ?? "reaches_me", email, email_on: true, can_decide: rank(role) >= rank("operator") };
};

function change({ body }: Req) {
  const requests = WANTS.find((w) => w === body.requests);
  if (!requests) throw new DemoError(422, `requests must be one of: ${WANTS.join(", ")}`);
  db.settings.put({ id: `alerts:${me().id}`, requests });
  return mine();
}

function test(): S["TestEmailOut"] {
  const { id, email } = me();
  if (nowMs() - (tested.get(id) ?? 0) < TEST_AGAIN_MS) throw new DemoError(429, "You just sent one. Wait a few seconds, then try again.");
  tested.set(id, nowMs());
  return { sent_to: email, problem: NO_EMAIL };
}

export const alertRoutes: Route[] = [
  ["GET", "/api/me/alerts", null, mine],
  ["PATCH", "/api/me/alerts", null, change],
  ["POST", "/api/me/alerts/test", null, test],
];
