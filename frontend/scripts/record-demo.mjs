// Records a running Oryn OS stack for demo mode (the hosted, backend-free build).
//
//   node scripts/record-demo.mjs [api base, default http://localhost:8800]
//
// It signs in as the local demo owner, reads the runs and the workspace's set-up, and saves them to
// src/demo/snapshot.json. It changes nothing on the server. Run clean-demo.mjs next: a recording has test customers and
// test times in it, and that script rebuilds the customers, bookings, messages, facts and log entries from the runs.
import { writeFileSync } from "node:fs";

const BASE = process.argv[2] ?? "http://localhost:8800";
const PASSWORD = "oryn-demo"; // the seeded local-only demo password
const OUT = new URL("../src/demo/snapshot.json", import.meta.url);
const RUNS = 140;

const session = await fetch(`${BASE}/api/auth/login`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: "owner@northwind.test", password: PASSWORD }) });
if (!session.ok) throw new Error(`sign in: ${session.status} ${await session.text()}`);
const { access_token, memberships } = await session.json();
const tenant = memberships.find((m) => m.slug === "northwind") ?? memberships[0];

async function get(path, query = {}) {
  const r = await fetch(`${BASE}${path}?${new URLSearchParams(query)}`, { headers: { Authorization: `Bearer ${access_token}`, "X-Tenant-Id": tenant.tenant_id } });
  if (!r.ok) throw new Error(`GET ${path}: ${r.status} ${await r.text()}`);
  return r.json();
}

const snap = { capturedAt: new Date().toISOString(), tenant, get: {}, runs: {} };
for (let before = {}; before && Object.keys(snap.runs).length < RUNS; ) {
  const page = await get("/api/runs", { limit: 100, ...before });
  for (const { id } of page.items) snap.runs[id] = { detail: await get(`/api/runs/${id}`), spans: await get(`/api/runs/${id}/spans`) };
  before = page.next_cursor && { before: page.next_cursor };
}

for (const path of ["/api/agents", "/api/tools", "/api/workflows", "/api/connectors", "/api/members", "/api/api-keys"]) snap.get[path] = await get(path);
for (const { id } of snap.get["/api/workflows"]) snap.get[`/api/workflows/${id}`] = await get(`/api/workflows/${id}`);
for (const table of ["invoices", "documents"]) snap.get[`/api/sandbox/${table}`] = await get(`/api/sandbox/${table}`, { limit: 50 });

writeFileSync(OUT, JSON.stringify(snap));
console.log(`recorded ${Object.keys(snap.runs).length} runs, ${Object.keys(snap.get).length} responses -> ${OUT.pathname}`);
