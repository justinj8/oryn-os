# Eight-minute demo

Start the stack with `make up` and open http://localhost:5173. The Overview fills with two weeks of
history over the first few minutes; you can start the demo straight away.

## 1. The overview (30 seconds)
Sign in as `owner@northwind.test` / `oryn-demo`. The Overview says in a sentence what the agents did in the
period, then what needs you, what is running now, what comes up next and what just happened. The numbers
(outcome value, completion rate, cost, hours saved) are computed from real run rows, and estimates say so.

## 2. A lead that needs a manager (90 seconds)
1. Open a second browser profile (or a private window) and sign in as `admin@northwind.test`.
2. As the owner, go to *Simulators* and send **New lead asking for a 15% discount**.
3. The run appears under *Running now*, then waits for approval.
4. As the admin, open *Approvals*. The card shows the amount, the tool, and every reason it was held
   ("a discount of 15% is over the 10% limit", "an action like this always needs a person"). Approve it.
5. The run turns *Completed*. Open it: the trace shows Sales qualifying, the approval, the discount
   applied, the handoff to Scheduler, the booking and the confirmation email, with tokens and cost per
   model call.

Point out: whoever starts a run can't approve it while someone else could, an operator can't approve
admin-level refunds, and a second person who presses *Approve* is told it has already been decided.

## 3. Talk to an agent (60 seconds)
In *Simulators*:
- **Website chat:** "I'd like to book an appointment", then "the first one works".
- **Phone (Twilio):** the same over SMS or a voice call. The simulator posts the exact form payloads
  Twilio sends to the real webhooks and reads back the TwiML.
- **Email:** "What is your refund policy?" gets an answer from the knowledge base.

Then try "Please refund $750 on INV-1001" in chat: the agent replies that a manager is checking, and an
admin-level approval appears.

Last, start a new website chat with "I want to talk to a real person". A request appears under *Approvals*
with the conversation: write a reply and it shows up in the chat under the visitor's eyes, then *Hand back to
Support* with a note, and the agent carries on from there. *Pause* on an agent's page is the other half: its
work waits, customers go to a person, and everything carries on when you resume it.

## 4. Crash the worker (60 seconds)
```bash
./scripts/chaos.sh
```
It fires a lead, approves it, kills the worker while the Scheduler is mid-booking, starts a new worker
and waits. The run completes with exactly one booking. In the trace, the crashed attempt's spans are
marked *interrupted*, followed by a retry.

## 5. When an agent gets stuck (60 seconds)
1. As the owner, send **Support ticket: refund on an invoice we can't find** from *Simulators*.
2. As the admin, open *Approvals*. This one is a **question**: the support agent can't find INV-1097 and
   asks which invoice the customer meant. Answer "It's INV-1003". The agent looks that invoice up and
   asks for approval of the refund, which is the next request in the queue.
3. Back on the discount from step 2, try *Edit* instead of *Approve*: set 10% and *Approve with changes*.
   The deal gets 10%; identifiers are locked, and an edit that would need a more senior role is refused.
4. The *History* tab shows **step failed** requests from the backfill: the support step escalated, and
   the workflow's "if the support agent gets stuck, ask a manager" turned it into a choice of retry (with
   a note for the agent), skip or stop.

## 6. The calendar and scheduled tasks (60 seconds)
Open *Calendar*. The week shows what the agents will do (the *Morning invoice sweep* every weekday at
8:30, the weekly KPI report on Monday, *Month-end numbers* on the last day), the meetings they booked,
and any request deadlines. Click a run: skip just that one, or run it now. Click an empty slot: block
the time (agents won't book into it) or schedule a task there. Under *Schedules*, try *New scheduled
task* → *Monthly* → "1, 15, last": the preview names the next five runs. *More options* has the rest
(window, max runs, overlap, catch-up, random delay, ask first). On *Agents*, pick any model (Claude,
OpenAI, Grok or an open-weight model) and its fallbacks.

## 7. Make an agent and try it (60 seconds)
*Agents → New agent*. Type "An agent called Dunning that chases overdue invoices by email and text.
Check with me before sending anything. Never contact customers on weekends." and *Draft it*: it's built
on Collections, keeps your rule, asks before sending, and lists what it assumed. *Create agent*, then
*Try it* with "Chase every invoice more than 14 days overdue": the steps show what it read, what it
*would* send and who it would have asked, and nothing was sent. Change how much it may do alone and save;
*History* shows the change and can restore the original. In a workflow, "have the dunning agent …" now
names it.

On *Sales*, run a practice with a 15% discount request and press *Save as a test*: it suggests
"finishes, asks before crm.apply_discount, hands off to scheduler". Add it, then untick
`crm.apply_discount` in Settings and press *Test these changes*: the test fails and says why, and
nothing was saved.

## 8. Build a workflow from a sentence (45 seconds)
*Workflows → New workflow*, pick an example (or type your own), *Build workflow*. Each clause is tagged
with how it was understood; anything not understood is a visible warning, never silently dropped. Try
"If it fails, try again once, then ask a manager. Spend at most $1 per run." The graph shows the branches
and what happens when a step fails. Before you save, the check lists anything worth a look (another
workflow on the same trigger, an agent that doesn't exist). *Preview* shows which path recent real events would
take, and on a saved workflow *History* shows what changed between versions and restores any of them.
Runs in progress keep the version they started with. On a saved workflow, click any step on the
diagram to change it, add a step after it or delete it, then save the result as a new version.

Press *Rehearse*, before or after saving: it fills in an invented customer (or pick a past event), and
*Start the rehearsal* runs the whole workflow without reaching anyone. Read what each step would have done,
with the exact messages and who'd have been asked, then choose *Decline everything* and rehearse again to
see the other path.

## 9. Tenant isolation (15 seconds)
Sign in as `owner@brightsmile.test`: a dental practice with its own agents, workflows and history, and no
way to see Northwind's. Isolation is enforced by Postgres row-level security, not by filters in code.

## Optional
- Temporal UI at http://localhost:8233 shows every workflow's event history (*Open in Temporal* on a run).
- *Connectors → Simulate an unreliable service* adds failures and latency to watch retries in traces.
- Set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` in `.env` to run the same flows on Claude.
