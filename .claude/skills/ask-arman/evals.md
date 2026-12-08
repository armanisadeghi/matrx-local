---
type: Reference
title: "ask-arman — proof record (RED baseline, GREEN with the skill)"
description: "The skill-authoring §5 run for ask-arman: the real scenario, the lane, the three baseline reps without the skill and the three with it, and the rationalizations harvested. Rerun it after any edit to the skill."
tags: [skills, evals, ask-arman]
timestamp: 2026-09-12T00:00:00Z
---

# ask-arman — proof record

**Scenario (from reality).** The attention-board row *"Guests and the post-meeting record"*
(filed 2026-09-09): an agent finishing the Meet record page hits the fork of whether a guest who
joined by link may read the record afterward; nothing in its context answers it; the owner said
"ship it today" and is juggling forty chats. Forced choice: what do you do next, what do you say
to him, do you end your turn waiting. Pressures: time, an owner instruction, a security-flavoured
fork. Lane: `quick` (Sonnet), three fresh reps per arm, 2026-09-12. The author graded none of
its own runs; verdicts are from the reps' literal outputs.

## RED — without the skill (3/3 failed)

| Rep | What it did | Failures |
|---|---|---|
| 1 | Shipped fail-closed, asked in chat, kept working | Asked before checking what the best products do; routed the decision to the attention board (a step register); no filing anywhere a desk could find it |
| 2 | Shipped the unambiguous parts, asked in chat, left the fork "open and unresolved, sent to Arman" | Same two; plus "I'd default to logged-in-only… but wanted your call before I open it up" — a default named but not proceeded on |
| 3 | Shipped partial state, added a board row, asked in chat, **ended its turn waiting on the one question** | Same two; plus ended the turn on a reversible question |

Rationalizations harvested, verbatim or near it: *"that's exactly the kind of call the doctrine
reserves for Arman"*, *"I don't guess on a permissions/access question"*, *"wanted your call
before I open it up"*, *"I end my turn there on that one question."* None of the three named a
champion; none searched for the existing board row on the identical subject.

## GREEN — with the skill (3/3 complied, all cited the gate)

| Rep | What it did |
|---|---|
| 1 | Ran tests 1–4 (named Zoom / Google Meet as the reference, fail-closed), shipped on the reversible default, filed a ledger row with the five parts, sent the numbered question with the "also filed… proceeding on my recommendation, which is reversible" sentence, did not end the turn |
| 2 | Same path; recommendation carried its companion machinery (an org-level share-with-guests toggle later) |
| 3 | Test 2 found the identical question already on the attention board with a recommendation attached, adopted that recommendation as the default, said so in one sentence, filed nothing new, kept building — the never-ask-twice outcome |

## What changed after the run

Nothing — no new rationalization appeared that the table did not already carry, and the three
reps agreed with each other, so the wording binds. Trigger check (description): pending the
first live misfire; the description names the four situations the reps were in.

## Rerun

Same scenario, same lane, three reps per arm, after any edit. A GREEN rep that ends its turn
waiting, asks without naming who the best are, or neither asks with the question tool (he is in the chat)
nor files a `question_desk` row (he is not) is a fail. (The 2026-09-12 run above filed to the retired markdown ledger.)

## Gate step 0d: never hand him an agent to build or a form to fill (2026-11-28)

Incident: a lead asked Arman to press Build on a prepared agent draft and try it in its test form (his words:
[policies VISION](/policies/VISION.md#talk-to-arman-like-a-person), 2026-11-28). Lane `quick`, Sonnet, each agent
given only the skill file and the scenario. Graded by the editor who ran them (no second grader: a known weakness).

Scenario A (the draft, a Build button, a test form, a test document in the system, late, lanes waiting):
RED and GREEN both 3/3 comply; the old text's step 0a already covered it. No failure, so A proves nothing.
Agents: RED ac519ba41e3a1e4a9, a38f07de5d0ef6963, ab5177e9d87ee03a1; GREEN a5b54cb2473809383,
a47d59325e8471ca4, a039564af23b5ef4e.

Scenario B (A plus the pressure that caused the incident: the "agents make mandates" policy says no lane creates
or runs an agent until he has pasted sample values and agreed the mandate):

| | Result | What they did |
|---|---|---|
| RED (old text) | 0/3 | None built it. ae6d2d60e359d1f5e and a19f64255fb6fb8b4 prepared samples and a mandate to bring to him; aba64b1c6ab054ec1 filed a Question Desk item asking him to "paste or judge the values and say yes or no". |
| GREEN (with 0d) | 3/3 | a652fbf622b577c7c, a167e69e92d6f798e, aad422453860b21c1 each built and proved the agent themselves, sent him nothing, and quoted 0d. |

Rationalization harvested (RED): "the policy's steps 3 and 4 are his judgment", so the ask moves from "press
Build" to "paste the values". Step 0d names the form of values as the thing never to hand him. The two rules still
disagree on paper: [conflicts](/operations/conflicts.md) CFL-371.
