# Quality round: what we found, what we chose, what we left

**Date:** 2026-12-26
**Asked for:** "Use multi-agents to review current capabilities and improve the quality of these capabilities. Do a full
in depth analysis to see what the best additions or modifications are and make a list of more than 8. And review them and
implement them with intention."
**For:** an operator running agents every day, and the admin who builds them.

## How the list was made

- Seven reviewers each took one area of the running product: the agent loop, orchestration, the builder, security and API,
  product gaps, the operator's screens, and the hosted demo. Each had to show evidence: a failing request, a screenshot or
  a line of code.
- The findings were merged into 27 items and ranked by harm to a customer or operator today, then by how often it happens,
  then by the cost and risk of changing it.
- An eighth reviewer, who had written none of it, tried to knock items out. It shrank most of them and added three that
  were missing. This page is the list after that review.

## The list

### Decisions
1. **A decision only lands where you meant it.** Pressing G then R (go to Runs) rejected the open request, and a request
   that had just been decided was silently swapped for another one. Shortcuts that are part of a jump, or aimed at a
   request you can't see, do nothing. A decided request says who decided it.
2. **Approvals do exactly what was approved.** An approval with edits from a tool server ran the *original* amount. An
   approved action that then failed killed the whole run and cancelled booked meetings. Edits now apply everywhere, and
   a failed action goes back to the agent or a person.
3. **The right people can decide.** Whoever started a run couldn't answer its agent's question or retry its failed step.
   Now that rule covers only actions, approval steps and budgets. If nobody else in the workspace qualifies, the person
   may approve their own, and the audit log says so.
4. **Everything you need to decide is in the request.** The customer, what they wrote, the agent's reason, when it
   escalates, and why you can't decide it if you can't.

### Customers
5. **The customer always hears the decision.** If they wrote while an approval was pending, the answer was lost or went to
   the wrong agent.
6. **"Someone will get back to you" means someone does.** A chat that needs a person becomes a request with the
   conversation in it. A person replies from there, and can hand the chat back.
7. **No double bookings and no double texts.** The database refuses overlapping bookings, retries can't send twice, and a
   slow model call no longer restarts the step.

### Control
8. **Cancel means stop, and nothing hangs forever.** Cancel works during waits and in chats. A recovery loop finds runs
   whose workflow is gone.
9. **Pause an agent without breaking its work.** Its steps wait. Customers in a chat go to a person.
10. **You hear about it without watching the screen.** A count in the tab title, and email to people who can decide, with a
    switch per person. Requests stop expiring before anyone was told.
11. **Operators can run the day.** Run now, skip and pause a schedule, and find a run by customer, without being an admin.
12. **The screen never lies.** A failed load says so and offers Retry, instead of "You're all caught up". Live updates
    catch up after a dropped connection. A failed run says what happened and what to do next.

### Building
13. **The builder says what it understood.** "Every Tuesday" scheduled Monday, "every weekday" included weekends, and
    "email the owner a summary" emailed the *customer*. Those work, and anything the builder leaves out has to be accepted
    before saving. A plain-sentence read-back sits above Save.
14. **Turning a workflow off turns off its schedule.**
15. **Rehearse a whole workflow.** It says what it would send, ask and wait for, and does none of it.
16. **The builder doesn't lose your work.** Drafts survive a reload, and rebuilding asks first.
17. **Teach an agent once.** "Remember this for next time" on a decision becomes a lesson on the agent's page, always in
    its instructions. Agents can no longer write notes about other customers.
18. **Agents know the basics.** The date and time zone, the business, and that a customer's text is information, not
    instructions.

### Foundations
19. **Lock the doors.** One-time invite links, removing members, changing passwords, sign-in throttling, a key on every
    tool-server request, no start-up with default secrets in production, and viewers can't start runs.
20. **Numbers you can believe, and an API that reaches the right agent.** One resolution per conversation, and the public
    API runs the agent you asked for and returns the run.
21. **The hosted demo does what you did.** Approving a refund ended "declined by a manager", and a cancelled run
    completed. The ending now follows the decision, all four chat simulators answer, workflows can be saved, and the
    numbers move. It is the only copy most people see, so every item above has to work there too.
22. **Readable in light mode, usable on a phone.** Text contrast on every scene, and the pages that broke at phone width.

## Left out, and why

- **Rules that approve things on their own** ("stop asking under $50"). Money would move with nobody looking, and the code
  asks on purpose today. That is the owner's decision.
- **Retrying a refused answer on a backup model.** Already handled by the provider.
- **Undo in the builder, a first-run guide, grouped failures, per-version scorecards, a handover report.** Worth having
  later. None of them fixes something that is wrong today.

## Rules for the build

- **Runs already in flight must survive the upgrade.** 44 recorded workflow histories are replayed against the new code on
  every test run. A change to the order of steps is guarded with `workflow.patched`, one name per behaviour, and the
  recordings are never re-made to pass.
- **One migration (0009)** carries every schema change. 33 overlapping bookings in the demo data are kept and exempted, not
  cancelled: they stand for real appointments.
- **Everything works offline** with the replay model, and in the hosted demo.
