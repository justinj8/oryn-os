# Agent tests, and editing workflow steps on the diagram

**Date:** 2026-11-30
**Asked for:** "Do 1 and 2" from the proposed upgrades: test cases for agents, and editing a workflow
step on its diagram.

## 1. Agent tests

**Why.** Agents change often (instructions, tools, models). A change that breaks something showed up
only when a customer saw it.

**What.**
- A test is a goal, what came in, and expectations a person can check against a trace. The kinds are:
  - finishes, or hands it to a person
  - uses a tool, or never uses one
  - asks before a tool, or asks a question
  - hands off to an agent
  - its summary mentions something
  - costs at most an amount
- A test runs as a practice run, so nothing real happens. It's graded when its run finishes.
- Tests run from the agent page, all at once or one at a time, against the saved settings. *Test these
  changes* runs them against unsaved settings before saving.
- *Save as a test* on a finished practice run starts a test from what that run did.

**Calls made.**
- Grading is deterministic, read off the trace, not done by a model.
- Results are graded when they're read, not by a workflow hook.
- A test run on unsaved changes never changes a test's status.
- An agent can have at most 25 tests.
- Writing a test needs an admin; running tests needs an operator.

See ADR 0008.

## 2. Editing steps on the diagram

**Why.** Changing one step meant re-describing the whole workflow in words.

**What.**
- Click a step on the graph, or tab to it and press Enter, to edit it. What you can change depends on
  the step:
  - **Agent step:** its agent, goal and model.
  - **Condition:** its test and its yes and no paths.
  - **Approval:** who approves.
  - **Wait:** how long.
  - **Notification:** what it sends.
  - **Parallel step:** the agents that run in parallel.
  - **Any step:** where it goes next, its id, and its failure rule (for agent, notification and
    parallel steps).
- Add a step after it, or delete it.
- Links between steps stay right:
  - renaming a step renames every link to it
  - deleting a step sends its links to what came after it
  - inserting a step keeps the flow running through it
- Changes show on the diagram at once and are checked by the server's own rules as they're made. They
  are saved as a new version or discarded.

**Calls made.**
- Editing is client-side on the definition, and the server's check stays the authority.
- Conditions take new steps on their yes or no path, not "after" them.
- Only admins see the editor; everyone else sees the plain diagram.
