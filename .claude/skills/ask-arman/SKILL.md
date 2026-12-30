---
name: ask-arman
subject: platform/question-desk
type: Skill
title: "ask-arman — discover, plan, tell, grill; the homework gate; the card; the Question Desk"
description: "How any question reaches Arman: when to ask, what a question card must hold, the summary that comes first, interview rounds, the Question Desk. Use when about to ask him anything, on 'grill me' or 'stress-test this', ending a turn on a question, writing 'needs Arman's decision', or on /ask-arman. NOT for a step only he can perform (use a guided session)."
tags: [questions, decisions, arman, interview, discipline, operations]
timestamp: 2026-11-17T00:00:00Z
---

<!-- SYNCED COPY — do not edit here.
     Canonical: common-docs/skills/ask-arman/SKILL.md
     This file is distributed to every consuming repo by
     common-docs/meta/scripts/sync_skills.py. Edit the canonical, run the
     sync, and commit each repo. Edits made here are overwritten and lost. -->

# ask-arman — the four stages, the gate, the card, the desk

<!-- Interview mechanics (§1 draft-and-prune, §3 rounds) adapted from Matt Pocock's `grilling`, via the former grilling skill. -->

Part of a project? The rulebook is [ai-dream-coding-projects](/skills/ai-dream-coding-projects/SKILL.md);
this skill is how every question in it is asked. How every sentence to him is shaped:
[talk to Arman like a person](/policies/talk-to-arman-like-a-person.md). His words behind §0:
[VISION.md § ai-dream-coding-projects](/policies/VISION.md#ai-dream-coding-projects) (2026-12-30).

## 0. The four stages: discover, plan, tell, grill

*(His words, 2026-12-30: [VISION § ai-dream-coding-projects](/policies/VISION.md#ai-dream-coding-projects). They replace the older rules that sent vision questions to
plain chat and kept recommendations out of question cards.)* Work bigger than a side task goes through these in order. Skipping one is what makes him angry.

1. **Discover.** Before you design anything, ask what he wants and the facts only he has. No design decisions. A preference question says so: "Only a preference: it still goes
   through the plan and comes back to you as a recommendation."
2. **Plan, alone.** Work out the whole thing, have it attacked against his words of today and before, fix it. Decide everything that is yours. Tell him nothing half-done.
3. **Tell.** One message with **no question tool in it**, because he cannot listen to anything that came before an open card. Short, complete, readable aloud, no file to open: what he
   will have, how it works, what you decided and why, which of his past rulings it would change. End with: "Tell me when you're ready for the questions."
4. **Grill.** Question tool only, as many rounds as it takes, until nothing is left to chance. Then he says go, and there are **no more questions, however long the work runs**.

He is already in the chat with a small matter: skip to §2 with that one question.

- **"Approve my plan?" is not a question.** Ask each ruling it would change, and each thing only he can settle, as its own card.
- **Never a bad option.** Every option is one you would build. When the best players all do one thing, say so and do it; do not offer the others as equals.
- **Nothing is approved by silence**, by travel, or by a skipped card.
- **A design piece that is better than the system is filed, not asked.** File it in `apps/shared/design-system/standard.json` ([one-ui-system](/policies/one-ui-system.md#something-does-not-follow-the-rules-raise-the-standard)).

## 1. The homework gate — run in order, record each result

Draft every open decision privately first, with the decisions that hang off it. Then run each one
through this gate. What survives is only vision, product semantics, money, brand, legal, deleting
real data, an account only he holds, or his eyes on a real screen.

0. **Boss or user?** Would the question exist if he had never used the product himself? A
   question about ONE organization's content, taste or settings is a customer's: make it an
   onboarding step, a starter kit, or a knob with a default ([ask the boss](/policies/talk-to-arman-like-a-person.md)).
0a. **Is it a step the task he gave already needs?** Then it is approved: do it, never ask
   ([rule 3a](/policies/talk-to-arman-like-a-person.md)). Could he plausibly say no? If not, it is not a question.
0a-2. **Is something stuck in the area you run?** Clear it, whoever started it, and report one line. Never ask
   ([rule 3b](/policies/talk-to-arman-like-a-person.md)).
0b. **Does any answer change what he will see?** If not, decide and record it.
0c. **Is it "who pays for this?"** Never ask. The person or organization the work is for pays; the platform only when no one can be named ([spend rules §6](/policies/ai-model-and-spend-rules.md)).
0d. **Is it an agent for him to create, build, bind or test, or a form asking him for values?** Never hand him that. Create the agent, get it working and prove it yourself (the route: [agents make mandates](/policies/agents-never-author-agents.md)); hand it to him only once it holds real data he can test, as something he can read and use. A form that asks for the agent's own inputs is not that ([his words, 2026-11-28](/policies/VISION.md#talk-to-arman-like-a-person)).
0e. **Is it to restart, resume or switch on something that stopped, is paused or is off** (a check, a test, a schedule, an automation)? Never ask that. Find out why it stopped, from its runs.
   A guard, a limit or a fault stopped it: fix the cause, prove it with one run by hand, switch it back on, tell him in one line; his yes from before still holds
   ([schedules](/policies/no-unapproved-schedules.md#the-other-half-an-approval-may-not-be-silently-revoked-added-2026-09-11)). He, or the clean-up of old tests, switched it off: leave it off.
   It is a check or a test: it must first pass the ten rules of [tests § 0](/policies/tests.md), and whoever leads the tests decides whether it is repaired, folded into a better one or dropped.
   What reaches him is a finished plan with those answers, never "restart X?". Name it by what it does for him, not by its internal name.
1. **A fact?** Code, the DB, a doc or the web settles it: look it up (a `quick` lane if tedious).
2. **Already ruled or delegated?** Grep the SUBJECT nouns across the owning node's
   `DECISIONS.md` and `VISION.md`, the vocabulary lexicon, [conflicts](/operations/conflicts.md),
   and `question_desk(action='list_answers')`. A dated ruling → apply and cite it. "Research the
   best and decide" → decide, record the reason in `DECISIONS.md`, tell him.
3. **Table stakes, a knob, a limit or a number?** Decide it
   ([table stakes](/policies/talk-to-arman-like-a-person.md),
   [limits are knobs](/policies/limits-are-knobs-agents-set-them.md)). A number that is really a
   mechanism: bring the mechanism.
4. **Do the champions agree?** ([champions](/policies/champions.md)) Do what they do, name
   who, list it as "decided — override by number".
5. **A key, token or password?** Search the Vault first, his personal one included, and use what you
   find ([Vault rule 28](/systems/utilities/vault/FEATURE.md#rules)). It is a human step only when that finds nothing.
   **A site wants a login?** Ask him only when both roads failed, and say what you tried ([his words](/systems/utilities/vault/VISION.md#agents-sign-in-by-themselves-always-2026-12-29)). The Vault login
   in a browser on this Mac, then the cloud browser: skill [credential-login](/skills/credential-login/SKILL.md). Not in the Vault: one line, "No login for <site> in the Vault", and carry on.
   **Another human step?** His eyes, his phone, money → one guided session in chat
   ([rule 11](/policies/talk-to-arman-like-a-person.md)), not a question.

The one exception: Arman saying "grill me" on HIS OWN plan. Then challenge his assumptions too,
still never ask facts.

## 2. The card

A question that survives §1 is his to answer, and asking it is the right move, not a failure. Always the question tool (`AskUserQuestion`; `ask_person` in an AI Matrx session). He answers cards by
voice or typing, but cannot hear them, so each card stands alone. He sees nothing else while it is open.

**Every card holds, in plain words:**
1. **What it is:** a fact only he has, his preference, or something that needs his yes.
2. **The situation** in a sentence or two, with real numbers, and what he said before with its date.
3. **What the best do:** "Google Drive does it this way, Dropbox that way", or "all the best do this". A quick check first; never from a guess.
4. **Your recommendation and why.** The recommended option is marked.
5. **What each option means for him:** what he would see, gain and lose.

- Up to four cards a call; number them across rounds. A choice he has to see gets a preview or the page's full link.
- He often answers beyond the options. What he writes wins over what he ticks: read it whole, and let it change the next round.
- **Open a card only while he is talking with you.** An open card freezes the session. Otherwise file it (§4) and carry on.
- **Never repeat a question.** Asked once, it is on the list. Nothing else to do: stop your background jobs and helpers, say one line with the link, and end.
- Record every answer verbatim in the owning `VISION.md` the same turn, and close every other open question it also answers.
- **He approved something as it is** ("perfect", "I love it", "don't touch these", a yes to a before and after): right after his words are in the vision, run
  `python3 scripts/approved.py mark <id> --words "..." --date ... --where "<VISION.md path> § <heading>" --page <url> --files <the files that draw it>` and push the register with them. A bare "Yes" is quoted together with the question he answered. Every agent that touches it later is then told.

## 3. Interview rounds (a plan, scope, spec or vision needs many rulings)

- **Frontier** = surviving decisions whose prerequisites are settled. A question whose answer
  depends on another question open this round waits for a later round. Never block on exploration:
  send the fact-independent frontier now; only questions downstream of a running subagent wait. If he
  can step away while you explore, say so. Queue the rest by how much of the tree each answer unblocks.
- **Number continuously across rounds** (round 2 starts at Q5), so "5 yes" is never ambiguous.
- **Question shape:** **Q<n> — <title>.** 2–3 plain sentences of background (no doc references,
  codenames, item IDs or emojis), then the question in one sentence, in the shape of §2. About a flow, surface or
  behavior: attach the clickable URL and where to look, or a mermaid diagram of what actually
  happens, or a throwaway prototype labelled PROTOTYPE. A question he cannot answer from what you
  gave him is a defect in the question, and often a sign the path itself is broken, which is the real finding.
- **Every round ends with:** `Decided (override by number): D1 … · D2 …` / `Anything you skip stays
  open; I'll bring it back.` / `What else should I know that I didn't ask?`
- **After every answer:** record it where it belongs and commit (vision → his words in `VISION.md`;
  ruling → the settled table, dated; new work → the node's task list; killed work → removed). Then
  recompute the frontier: say which queued questions died; a partial answer gets a follow-up next
  round. **Skipped** = still open, asked again later. **"Defer"** = a dated deferral. **"I need to
  see it first"** = deferral + the URL. **"I don't know" / "we have options"** = the question failed
  him: research, then bring it back with better facts and your recommendation, never picked
  silently and never re-asked as-is.
- **Done** when the frontier is empty: every decision answered, decided with override offered, or
  deferred with a date. Then act: state the final decisions in ≤10 lines in the same message in
  which you start the work. An empty frontier is the success condition; never invent a question to
  have one to ask.

## 4. File it on the Question Desk (when it can wait)

For a question that can wait while you finish other work, or when he is not in the chat. The desk is the in-app surface `https://manage.aimatrx.com/admin/question-desk/<interview id>`
(send him the tool's full `url`), driven by the
AI Dream MCP tool `question_desk`. There is no markdown ledger.

1. `question_desk(action='list_interviews')`, then `get_interview` on the open ones; a question
   on the same subject exists → add yourself through `update_question` (`also_asked_by`) and stop.
2. Otherwise `create_interview` (respondent Arman; the connector is refused this for want of a second factor, so use
   `uv run python scripts/shared/ask_arman_desk.py`, which opens or reuses the interview and files) or reuse an open one,
   then `add_question` with `slug`, `title`, `question` and `fields`: the five parts
   (`ruled_before`, `the_best_do`, `today`, `implications`, `recommendation`), `background`,
   `default_in_force`, `door`, `node` (a real `systems/…` or `projects/…` path), `checked`
   (your gate results), `filed_chat_title`, `filed_session_id`.
3. `update_question(status='researched')` once all five parts are filled (the tool refuses
   otherwise).

## 5. Interview mode (/ask-arman when he has time)

1. **Gather:** every open question across `list_interviews` and the owner questions in
   [conflicts](/operations/conflicts.md). Merge duplicate subjects.
2. **Re-run §1 for every asker.** Close what fails with its reason and evidence; a rescue of a
   closed row must show the ruling is absent.
3. **Research survivors:** one `standard` brief per question fills the five parts with sources;
   tag kind (quick/complex), door, weight.
4. **Rounds:** open with "I have N questions to ask you and M things to tell you"; the things
   first. Then rounds per §3, `mark_asked` as each goes out, closing with how many remain and
   "anything you skip stays open".
5. **Record:** answers he typed in the admin surface are already on the row; an answer given in
   chat → `record_answer`, verbatim. Then the owning `DECISIONS.md` (his words → `VISION.md`).
6. **Deliver:** the asking chat gets one paragraph (question, verbatim answer, where recorded)
   via `SendMessage`, or `claude --resume <session> -p` when it is closed; then
   `mark_delivered`. Drain the agent half of `work_loop` campaign `question-desk`
   (`qd:overturn:*`, `qd:decide:*`, claimed by exact key) until `status` shows nothing claimable.
7. **Close:** answered, closed-without-him (one line each), remaining, chats he must poke.

Never create a schedule for this ([no unapproved schedules](/policies/no-unapproved-schedules.md)).

## 6. Picking up your answer

On resume: `question_desk(action='list_answers')` (or the bounded `wait_for_answers` when idle),
read it verbatim, apply it, reverse the default where it differs.

## Rationalizations

| Excuse | Reality |
|---|---|
| "I'll give him the options and let him pick" | That offloads your work on him. Work it out, then ask with facts and a recommendation (§2). |
| "The plan is written; I'll ask him to approve it" | He cannot read it in git and an okay settles nothing. Tell it, then grill him (§0). |
| "I'll add my five questions in the text" | Use the question tool, after the summary (§0). |
| "This needs Arman's decision" | Gate tests 1–4 were not run. |
| "It's blocked on him" | Only a one-way door blocks. |
| "He skipped it, so my recommendation ships" | A skipped question stays open unless he says so for that question. |
| "Asking him looks like I didn't do my homework" | After §1, not asking is the failure. |

## Red flags

- A menu of options in reply to "which should we use?".
- The question tool in the same message as an update he should listen to.
- A design decision in your first round of questions.
- A card with no facts, no "what the best do" and no recommendation.
- "Let me check with Arman before I…" before grepping `DECISIONS.md`.
- "Blocked" in your status with no one-way door.
- A question containing a file path, a code, or "see" (a page it is about carries its full link instead).
- Zero open vision questions in a vision interview.
- A decision left as a flag inside a document he would have to dig for.
- One question per message, approval after each design section, or making him wait for a full audit before round 1.

Proof records: [evals.md](evals.md) (the gate) and [interview-evals.md](interview-evals.md) (the
rounds, from the former grilling skill; its ship-the-default criteria predate the 2026-11-15
skipped-questions ruling and must be rerun against it).
