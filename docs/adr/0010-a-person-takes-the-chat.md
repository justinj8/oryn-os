# ADR 0010: A waiting customer is a request, and a paused agent keeps its place

**Status:** accepted

## Context
Two promises weren't kept. An agent that couldn't help told the customer "someone will get back to you", but
nothing told anyone, so nobody did. And the only way to stop an agent that was getting something wrong was to turn it
off, which failed the work it had in hand, or to cancel runs one by one.

## Decision
- **A chat that needs a person becomes a request**, of kind `customer`, in the queue of
  [ADR 0005](0005-ask-dont-die.md). Escalation, emails, roles and the audit log come with it. Unlike every other kind, no
  timer ever answers it: there is no safe default for a person who is waiting.
- **The promise is made after the request exists.** The customer is told that a person will reply only once the
  request is stored. If it can't be, the chat isn't held and the agent keeps answering.
- **While a person has the chat the agent is quiet.** What the customer writes is stored and shown in the request. The
  person ends it in one of two ways: hand it back, or close it. A reply alone doesn't hand it back, because one answer
  often leads to a second question.
- **Replies are the person's words, on the customer's channel**, sent as Temporal Updates with an id from the
  browser, so a second click or a retry delivers once. The agent hears about them as a note from the team, never as
  something the customer said.
- **Pausing is a wait, not a failure.** The agent stops before its next action and its step returns `paused`; the
  workflow waits for a signal and runs the same step again, in the same thread. What a person already approved still
  happens. The pause is read from the database on every turn, so a worker that restarts can't miss it.
- **A paused agent never keeps a customer waiting in silence.** Its chats go to a person, by the same request.
- **One waiting run per schedule.** An agent paused over a weekend wakes to one run of an hourly task, not sixty.

We considered a separate inbox for customers. It would have needed its own roles, emails, escalation and history, and
the people who answer customers and the people who approve refunds are the same people here.

## Consequences
- A customer's request can stay open for as long as nobody answers. It keeps reaching more people, and the chat's
  workflow stays alive for it.
- A phone call can't be answered by typing. Its request says which number to call.
- Resuming depends on a signal reaching each waiting run. The recovery loop sends it again every minute, so a lost
  signal costs a minute, not the run.
- Turning an agent off still means what it did: nothing new reaches it. Pausing is for "stop, I want to look".
