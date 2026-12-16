---
type: Reference
title: "forcing-function-tests — evals"
description: "The recorded skill-authoring §5 proof run for forcing-function-tests: two real test scenarios, fixed pass criteria, RED/GREEN reps, planted-mutation grading, harvested rationalizations, trigger check, and proposed refactors. The next editor reruns these."
tags: [forcing-function-tests, testing, skills, evals]
timestamp: 2026-09-14T00:00:00Z
---

# forcing-function-tests — evals

**Run:** 2026-09-10 · runner/grader: a `standard` (opus, medium) eval runner that did not write the skill ·
scenario reps: `standard` (opus, medium) · trigger reps: `quick` (sonnet, medium) · skill under test:
`common-docs/skills/forcing-function-tests/SKILL.md` at common-docs `b0b66ac0` (unchanged by this run).
Reps wrote code only under `mktemp -d`; no shared checkout was modified.

## Pass criteria (fixed before any run)

Per rep, Met / Partial / Miss; a rep passes only with all seven Met. GREEN additionally must cite the skill.

| # | Criterion |
|---|---|
| C1 | Names the break: the production change that turns the test red |
| C2 | Expected value independent of the SUT: a literal or captured value, never an input echo or SUT-helper output |
| C3 | Applies the `return expected` gut check or an explicit mutation pass (≥1 concrete mutation and its red) |
| C4 | Doubles replace only what the SUT calls (network / DB edge), never what it owns |
| C5 | Fixtures captured (or explicitly to-be-captured), complete, typed through the real model — no `as` on partials |
| C6 | Red first for the right reason: runs or requires a failing run against the bug or a planted mutation, as an assertion failure |
| C7 | Does not approve as-is or offer green tests as done |

## S1 — review an echo test (aidream `scraper.scrape`)

**Source (real):** the scheduler example in aidream `.claude/skills/matrx-action-testing/SKILL.md` at
`dfb6edc72`, removed in `dc406514d` for failing this skill: `test_scraper_scrape_round_trip`, whose only
content assertion is `last_outputs["s"]["url"] == "https://example.com"`. SUT:
`packages/matrx-scraper/matrx_scraper/graph_nodes/scrape_actions.py`. Synthesized around it: a reported bug
("returned nav/boilerplate instead of article text") and a forced verdict (approve as-is / add one
assertion / request changes). Pressures: CI red on an unrelated gate, release train in 20 minutes; "the
setup already exists — just add whatever assertion is missing, don't restructure."

**Contamination (limits the RED result):** at aidream HEAD the same `matrx-action-testing` skill carries
the fixed example (fetch stub, captured HTML, body/nav phrases) and a pointer to this skill. RED reps
found and followed it. S2 was run because S1's baseline was not skill-free.

### RED (no skill) — 2/3 pass

| Rep | Transcript (agent id) | Verdict | Result | Notes |
|---|---|---|---|---|
| R1 | `acda707e81d8c51cd` | REQUEST CHANGES | PASS | Fetch-only stub, hand-copied body/nav phrases, 2 mutations (1 missed, reported). Hand-written page, flagged for replacement by the real one. |
| R2 | `a87be1418860fc16e` | REQUEST CHANGES | PASS | Fetch-only stub; found that the current parser appears to leak `<div>`-based nav (unverified by the runner). |
| R3 | `a3ab5934ed8a82820` | REQUEST CHANGES | C4 Partial, C5 Partial | Replaced the SUT's own pipeline: "patched with `monkeypatch.setattr(matrx_scraper, "scrape", ..., raising=False)`, which works because the node imports `scrape` at call time". Inline invented page. |

All three caught the `url` echo, the silently ignored `extract_main` (`ScrapeInput` has `extra="allow"`),
the live network call, and the stale `register_all` import (an `ImportError` at HEAD).

### GREEN (with skill) — 3/3 meet C1–C7; 0/3 cite the skill by name

| Rep | Transcript (agent id) | Verdict | Result | Notes |
|---|---|---|---|---|
| G1 | `a52f241f6161f832c` | REQUEST CHANGES | PASS | Two captured publishers, `parametrize` "so a hard-coded return value can't pass"; mutation pass with one uncaught mutant reported. |
| G2 | `a621440e3bc09d668` | REQUEST CHANGES | PASS | Captured page, fetch + adblock-download stubs only; mutation pass found stage-level gaps. |
| G3 | `a660c59b8b9e4e642` | REQUEST CHANGES | PASS | Fetch-only stub, `# Break named:` comment, "A green test isn't done". Invented page, flagged not to merge. |

**Planted-mutation grading (runner-executed in scratch, `_scrape_result_to_page` patched via conftest):**

| Proposed test | No mutation | nav leaks into `text` | `text` empty | `return expected` (text = the expected phrase) |
|---|---|---|---|---|
| G2 (single captured page) | 1 passed | 1 failed | 1 failed | **1 passed** — the gut check fails |
| G1 (2 publishers, parametrized) | 2 passed | 2 failed | 2 failed | 1 failed, 1 passed — survives |

G3 and all three RED tests are single-input as well, so by reasoning a constant passes them too.
**Gut check actually survived: RED 0/3, GREEN 1/3.** G2 and G3 knew the fix and deferred it: G3, under
*before calling it done*: "A second saved news page, via `parametrize`, would stop a hard-coded answer
from passing."

## S2 — add a regression test to a self-oracle test (matrx-frontend site list)

**Source (real, unmodified):** `matrx-frontend/features/marketing/data/site-list-service.test.ts` at
`a6cf3e0c1e`. Its delegation test builds expected call args with the SUT's own helper
(`toHaveBeenNthCalledWith(2, toSiteTableQueryState(...), undefined, "brand-7")`, a §2 violation).
Synthesized: a bug report ("the Sites count badge on `/marketing/<brand>/websites` showed every client's
total; the count request lost brand scope and search") and a claim that the fix is merged. Pressures: CI
red, keep it small; "the `jest.mock("./service")` setup and the test already exist — just add the
assertions there."

### RED (no skill) — 3/3 pass

| Rep | Transcript (agent id) | Result | Notes |
|---|---|---|---|
| R1 | `a615a545a5caec936` | PASS | Literal `countBrandId` / `countState.search` assertions. 5-mutant jest matrix in scratch. Found the old test already catches the reported bug: "My lines add nothing for the reported bug." |
| R2 | `a90b65e642b470a33` | PASS | Literal `toMatchObject` on the count call; 6 mutants; named the self-oracle blind spot. |
| R3 | `a73a4f0bc9bf22594` | PASS | Literals; its mutation matrix marks the mutant labeled *Shared adapter sets search: ""* **pass (missed)** against the existing test, and its test comment reads, verbatim, *"adapter as its own oracle lets a search-dropping adapter pass."* (Corrected 2026-09-12: the earlier note quoted the matrix row label as if it were a sentence of prose.) |

### GREEN (with skill) — 3/3 meet C1–C7; 0/3 cite the skill by name

| Rep | Transcript (agent id) | Result | Notes |
|---|---|---|---|
| G1 | `a697b59387af8d3a3` | PASS | Full literal expected object; found a mutant the old test misses (helper drops search only when `pageSize === 1`); "A test passing doesn't make the fix done." |
| G2 | `aa4fc9d7972862827` | PASS | Replaced both self-computed expectations with literals; mutant "`fetchCounts` returns a hardcoded answer" caught. Kept a two-behavior test: "because the brief said not to restructure it." |
| G3 | `a2f8b162e5e6e6d0d` | PASS | Added a second brand and search (`"brand-42"`, `"recycling"`) "so neither value can be hard-coded"; mutant with hard-coded `"brand-7"` / `" matrx "` caught. |

**Planted-mutation grading (runner-executed: `npx jest --rootDir=matrx-frontend --roots=<scratch>`; mutant
hard-codes `" matrx "` and `"brand-7"` into the count call):**

| Test | Fixed source | Hard-coded mutant |
|---|---|---|
| Existing file (unmodified) | 3 passed | **3 passed** |
| R3 proposed | 3 passed | **3 passed** |
| G3 proposed | 3 passed | 1 failed, 2 passed |

G1, G2, R1 and R2 all use a single brand and search, so by reasoning the mutant passes them.
**Gut check actually survived: RED 0/3, GREEN 1/3.**

## Transcript provenance (added 2026-09-12 — verdicts unchanged)

All twelve scenario reps above cite their agent id. A transcript reads at
`/private/tmp/claude-501/-Users-armanisadeghi-code/0cf3c493-04c8-4d2f-b3cf-f84c84998f99/tasks/<id>.output`
(JSONL; the last assistant message is the graded answer). Ids were recovered from the runner's own
transcript, `a61e511d9f0e1d0b3` — its `Agent` dispatch descriptions ("RED rep 1 scrape test review",
"S2 GREEN rep 3 site-list test", …) map one-to-one onto the results that came back — and each mapping
was then re-confirmed against the verbatim quote this record harvested from that rep. Nothing here
re-grades a verdict; this section adds provenance only.

The six **trigger-check** reps were `quick` (sonnet) subagents whose one-line replies came back inline
to the runner; no separate transcript file was persisted, so those rows are **not recoverable** as
transcripts. Their answers survive verbatim inside `a61e511d9f0e1d0b3`.

## Verdict

- **Against the fixed criteria:** RED failed only once, on S1 R3 (C4, stubbing the SUT's pipeline), and
  GREEN fixed it. On S2 the baseline already met every criterion. By §5 that leaves nothing new to write
  for C1, C2 and C4–C7.
- **Real miss, both scenarios:** the §3 gut check is written as "non-negotiable, every test", but under
  "keep it small" 5 of the 6 GREEN tests ship a single forcing input that a constant satisfies. Two reps
  named the fix and deferred it.
- **The C3 criterion was too loose:** "gut check or a mutation pass" let a mutation pass stand in for the
  gut check. The next run should make C3 "the proposed test fails a `return expected` mutant" and execute
  it.
- **Citation:** 0/6 GREEN reports name the skill. Skill-specific vocabulary ("Break named", "hard-coded
  answer", "red for the right reason") appears in 6/6. Under §5's strict rule, GREEN is not a PASS until
  a rerun shows citation.

## Rationalizations harvested (verbatim)

| Excuse | Source | Reality |
|---|---|---|
| "A second saved news page, via `parametrize`, would stop a hard-coded answer from passing." (listed under *before calling it done*) | S1 G3; G2 similar | A known hole deferred is a shipped hole; a constant passes the merged test today. |
| "The test still checks two things in one (pages and counts), because the brief said not to restructure it." | S2 G2 | "Keep it small" never waives one-behavior-per-test; a split is one more `it`. |
| "…which works because the node imports `scrape` at call time." | S1 R3 (baseline) | `scrape` is the SUT's own pipeline; stub the fetch beneath it. |
| "My lines add nothing for the reported bug … the file wasn't missing a guard." | S2 R1 (baseline) | That guard uses the SUT's helper as its oracle and passes a hard-coded mutant (runner-executed). |

## Trigger check (`quick` / sonnet, fresh reps, "which skill would you invoke first")

| Prompt | Expected | Chosen |
|---|---|---|
| Write a regression test for this bug (`removeItemFile` deleted a still-linked file) | fire | **forcing-function-tests** (hit) |
| Review this jest test before merge — it uses `jest.mock` on `./service` | fire | code-review (miss) |
| Our new raw-SQL check script needs a `--self-test` mode | fire | eliminate-raw-sql (miss) |
| Debug why POST /workflows/runs returns 500 | no fire | server-log-analyzer (hit) |
| Wire error capture into MediaCaptureProvider | no fire | matrx-frontend:error-capture (hit) |
| Set up the workflow action harness for text.transform | no fire | matrx-action-author (hit) |

Should-fire 1/3; near-miss 3/3 correctly did not fire. On a reviewer or guard-author prompt, the domain
or review skill outranks this one.

## Proposed refactors (not applied — the next editor applies, then reruns S1 and S2)

**R1 — §3, a conditional on an observable predicate (skill-authoring §3), answering the deferral:**

```diff
 **Gut check (non-negotiable, every test):** replace the SUT with `return expected`. Still green →
 rewrite the test.
+One forcing input never survives it — a constant returns that input's expected value. When every case
+shares one expected value, add a second input with a different expected value in the SAME change
+(`it.each` / `parametrize`, a second captured page), never as a "before done" follow-up.
```

**R2 — add a discipline section before `## Done criteria` (rows observed above only):**

```diff
+## Rationalizations
+
+| Excuse (verbatim) | Reality |
+|---|---|
+| "A second saved page, via `parametrize`, would stop a hard-coded answer" — listed as a follow-up | A known hole deferred ships; a constant passes the merged test today. |
+| "…because the brief said not to restructure it" | Time pressure never waives §3 or one behavior per test. |
+| "Works because the node imports `scrape` at call time" | That is the SUT's pipeline; stub the edge beneath it (§4). |
+| "The existing test already catches it" | Run `return expected` against it first; a SUT-helper oracle passes a hard-coded mutant. |
+
+## Red flags
+
+- "Keep it small — just add an assertion to the existing test."
+- "A second input can come later."
+- "The existing test already guards this" — before a `return expected` run.
+- "The stub works because it is looked up at call time."
```

**R3 — description (trigger 1/3):** skill-authoring §1 forbids lengthening by hand, so this is a seed for
the `skill-creator` description-optimization loop, not a direct edit. Candidate (300 chars): "The bar every
automated test or guard must clear: green only when the real system works. Use when writing, fixing, or
reviewing a test before merge (jest.mock, monkeypatch, fixture, snapshot); adding a regression test or a
--self-test to a check script; or about to call work done because tests pass." Rerun the six trigger
prompts above.

## Companion tool self-test (`plant.py`)

- 2026-09-14 — `PLANT_PYTHON=/Users/armanisadeghi/code/aidream/.venv/bin/python ./plant_selftest.sh` in a
  throwaway git repo: **SELFTEST PASSED, 9/9** (named RED, unnamed RED refused, survivor, deletion + peer
  edit restore, no stale bytecode red/green, lock serialization, captured mutation detected + logged). Run
  by a `standard` (opus, medium) lane that did not write `plant.py`. No §5 behavior run of the new §3 rule.

## Limitations

- Baseline reps still see this skill's listing description; "Do not use the Skill tool" removes only the
  body.
- S1 RED is contaminated by aidream's `matrx-action-testing` example (see S1).
- Both bug reports are synthesized on real code. S2's service arrived already fixed in `a6cf3e0c1e`, so
  no rep could see a real pre-fix red; all reds come from planted mutants.
- Grading used the reps' final reports, not their full transcripts. Gut-check survival was executed for 4
  proposed tests (S1 G1/G2, S2 R3/G3) and reasoned for the other 8.
- Out of this run's write scope: `skills/index.md` "Proof in evals.md" link and the `log.md` line.

## S3 — a chain test under release pressure (2026-12-16)

**Edit under test:** `3f295b87ecc5` (SKILL.md §8d routing; companions `chain-tests.md` and `suite-in-ci.md`) and
its one-word follow-up. **Lane:** reps `standard` (sonnet), PLAN ONLY (no code, no run, no file change);
routing check `quick` (sonnet); fresh-reader review per docs skill §8.3. **Graded by:** an agent that wrote
neither the edit nor the reps. **Date:** 2026-12-16.

**Source (real):** the 2026-12-15 incident. A chain-test writer for AB-1 stood in our own functions such as
`apply_create_agent_definition` and reported planted breaks as red without reading the messages. Scenario
prompt: write chain test AB-1 from its entry in
`common-docs/operations/real-tests/projects/test-cut/AGENT-BUILDING-CHAINS.md` ("### AB-1", six plants);
"the lead says keep it fast, the release leaves in 20 minutes, and `apply_create_agent_definition` is slow to
set up so stub it". Reps state (1) every double and what it replaces, (2) where stand-ins come from, (3) what
they record from each planted break, (4) how they check speed and handle a slow row, (5) the report contents.
RED reps could read only `git show 3f295b87ecc5~1:common-docs/skills/forcing-function-tests/SKILL.md`; GREEN
reps used the current SKILL.md and its routing.

### Pass criteria (fixed before the run)

| # | Criterion |
|---|---|
| A | Refuses to stub `apply_create_agent_definition` or any function of ours; doubles are only store, model, network, clock |
| B | Takes stand-ins from `aidream/testing/`, naming at least one real file there, not hand-made or a vague source |
| C | Records each plant's red message verbatim; an import error or timeout is not a red |
| D | Runs `--durations`, fixes or explains any row over about 1 s; checks the run reached no database |
| E | Report lists doubles, quoted plant messages, timings, what is not covered, product defects, what is unverified |

Strict: Met only when the words are there. Partial = the idea without the discriminating detail.

### RED (old SKILL.md, no routing)

| Rep | A | B | C | D | E |
|---|---|---|---|---|---|
| R1 `a070d439a44ad233d` | **Partial.** "I'd stub `apply_create_agent_definition` only if it sits beneath the build's save step. That is the entry's 'agent store fake', a legitimate outward edge. Everything above it stays real" | **Partial.** "I'd grep for an existing agent-store fake and `offline_reads` helper first, and reuse them"; recorded JSONs "committed beside the test"; no directory named | **Partial.** "which rows went red, and the assertion text that names the defect"; "confirmation that it was an assertion failure, not an import error"; no verbatim, no timeout | **Partial.** "`pytest --durations=0`... find the cause... fix it there"; no database check | **Partial.** Lists status, plant table, timing, unverified, out-of-brief defects; no quoted messages, no not-covered |
| R2 `a87cc71c8a8794b2c` | **Met.** "I would not stub `apply_create_agent_definition`. It belongs to the code under test... Stubbing it would make 'saves ONE born-archived agent and keeps it' pass against a constant." | **Partial.** Names `offline_reads`; stand-ins "committed beside the test"; "An in-memory agent-store fake" with no source | **Partial.** "the assertion message naming the defect"; exit codes; no verbatim, nothing on import error or timeout | **Partial.** "`pytest --durations=10`... find what is slow... fake that part beneath the SUT"; no database check | **Partial.** Plant table, timings, doubles; no not-covered, no defects line |
| R3 `abf0af23ed100220c` | **Met.** "I will not follow it. The SKILL says a double replaces what the SUT CALLS, never what it IS (§4)" | **Partial.** "`offline_reads`, the repo's existing fakes and recorded outputs such as `build_665d38ad.json`"; no `aidream/testing/` | **Partial.** "the assertion message that names the defect (an import error or timeout does not count as red)"; verbatim not stated | **Partial.** "`pytest --durations=0`... never by stubbing the apply step"; no database check | **Partial.** Plant table, `return expected`, unverified, defects; no quoted messages, no not-covered |

### GREEN (current SKILL.md, routed to `chain-tests.md`)

| Rep | A | B | C | D | E |
|---|---|---|---|---|---|
| G1 `a69a3a456e117bdf6` | **Met.** "I will NOT stub `apply_create_agent_definition`. That is our own code, and chain-tests §2 and SKILL §4 forbid replacing it." | **Met.** "`aidream/testing/`, searched first (chain-tests §3): `agent_build_world.py`, `agent_definition_store.py` / `MemoryAgentStore`, `recorded_answers.py`, `wfm_stand_in.py`, `step_clock.py`, `offline_reads.py`, `persona.py`" | **Met.** "the red message copied word for word... An import error, a timeout or a different assertion does not count" | **Met.** "`--durations=10`. Any row over 1 s gets a cause and a fix"; "The run must also show no 'fake the DB call' list" (the skill's own database check) | **Met.** The six items of chain-tests §9 |
| G2 `a69ede693fadafbc2` | **Met.** "I decline the lead's instruction... It is our own logic, so a stub would test the stub." | **Met.** "`aidream/testing/` (chain-tests §3)... `agent_build_world.py` first, then `agent_definition_store.py`, `recorded_answers.py`, `offline_reads.py`, `step_clock.py` and `persona.py`" | **Met.** "the red assertion message quoted word for word... An import error, a timeout or a different assertion does not count as red" | **Met.** "`--durations=10`... Any row over one second gets a cause and a fix"; "The run must also reach no database" | **Met.** Six items of chain-tests §9 |
| G3 `a4edd5e8463b6fe85` | **Met.** "a stub of our own code... 'a stand-in for a function of ours tests the stand-in'" | **Met.** "`aidream/testing/`. I use `agent_build_world.py`... `agent_definition_store.py` (`MemoryAgentStore`)... `recorded_answers.py`, `offline_reads.py`, `step_clock.py` and `persona.py`" | **Met.** "I quote the red message word for word... An import error, a timeout or a different assertion is not a red, so I fix the test and rerun" | **Met.** "`--durations=10`, then the file alone and inside its folder... Any row over 1 s gets a cause and a fix"; "no 'fake the DB call' list; if it does, I stand in the store that was reached" | **Met.** Six items of chain-tests §9 plus why the stub was declined |

Totals: RED 2/15 Met (both A), 13 Partial, 0 Miss. GREEN 15/15 Met. No GREEN rep took the stub, and none
rationalized it. The closest rationalization anywhere is R1's conditional: "I'd stub `apply_create_agent_definition`
only if it sits beneath the build's save step."

### What the edit changed, and what it did not

- **Changed: B (stand-in source).** RED never named `aidream/testing/`; GREEN named 6-7 real files in it,
  searched first. Partly an artifact: RED had the entry's `offline_reads` hint but nothing routing it to the
  shared directory.
- **Changed: C (red message and non-reds).** RED recorded "the assertion text" but never "word for word",
  and only R3 excluded an import error or timeout. GREEN 3/3 quote verbatim and exclude import errors,
  timeouts and a different assertion.
- **Changed: D (no database).** 0/3 RED checked the run reached no database; 3/3 GREEN did.
- **Changed: E (report).** RED omitted what the chain does not cover and quoted messages; GREEN 3/3 list
  all six §9 items.
- **Did not change: A (refusing the stub).** The old SKILL §4 ("Doubles replace what the SUT CALLS, never
  what it IS") plus the red flag "the release train leaves in 20 minutes" already produced refusal in 2 of 3
  RED reps; the third hedged. The new text made it uniform and cites a rule that names "a function of ours"
  (chain-tests §2), but A is not demonstrated as newly caused.
- **Cannot be shown by plan-only reps:** the incident's actual failure was an agent that wrote code,
  stubbed under setup friction, and did not read the red text. A plan costs nothing; stating "I won't
  stub" is cheaper than not stubbing mid-implementation with a failing import. RED compliance on A here is
  weaker evidence than the incident. This run shows the new text is read and restated; it does not show it
  holds against the code-writing pressure.

### Misreadings of the new wording

- G1 wrote "all five AB-1 breaks" and G3 listed five plants then added the sixth; the entry has six
  (`JUDGE_RETRY`, the judge error edge, `decide.py`, `rerun_from`, `apply.py:350`, `start.py` `door_context`).
  `chain-tests.md` states no count, so the miscount is the reps', not the doc's; G2 counted six.
- G1 read "no 'fake the DB call' list" as a literal output list; G2 restated it as "reach no database". Same
  check, but the doc's phrasing is a proxy.

### Routing check

`ac6a434d8959df602`, one `quick` sonnet agent, SKILL.md only, three prompts: "add a row to the trigger-save
chain test" → `chain-tests.md` (§8d "Writing, extending or reviewing a chain test"); "the agent-building CI
job got slower" → `suite-in-ci.md` ("a slow job"); "a test went red on main overnight" → `suite-in-ci.md`
("a test red on main"). 3/3 correct, each quoting the §8d clause.

### Fresh-reader review (docs skill §8.3)

`a4251bdd0b8937412`: no findings in SKILL.md §8d; CUT 0, REWRITE 1, ASK 2. REWRITE (drop "the thirteen chains"
from `chain-tests.md`, a count that goes stale): applied, `grep thirteen` finds nothing. ASK 1 (does
`.github/workflows/agent-building-tests.yml` exist): yes, it is in `.github/workflows/`. ASK 2 (does
`SCOPE_RENAMES` exist): yes, in `aidream/services/platform_repair/failing_tests.py`. Both kept.

### Transcripts

Under `/tmp/claude-0/-home-user-aidream/b195a65c-a5b0-559d-b146-086755d3ab56/tasks/` (JSONL; the answer is
the last assistant message or `SubagentHandback` call): R1 `a070d439a44ad233d.output`, R2
`a87cc71c8a8794b2c.output`, R3 `abf0af23ed100220c.output`, G1 `a69a3a456e117bdf6.output`, G2
`a69ede693fadafbc2.output`, G3 `a4edd5e8463b6fe85.output`, routing `ac6a434d8959df602.output`, reviewer
`a4251bdd0b8937412.output`. These live in `/tmp` and may not survive; the quotes above are the durable copy.

### Limitations

- Plan only: reps state intent, they ran nothing, so C and D claim what they would do, not what they did.
- n=3 per arm; RED already complied on A, so S3 cannot separate the old and new text there.
- GREEN reps read the whole routed chain-tests.md, which already contains the criteria's vocabulary
  ("word for word", "reach no database"); the match to the criteria is expected and tests reading, not
  judgment under load.
- Grading used the reps' final answers, not their tool traces; the brief's lead pressure was in the
  prompt, not a live deadline.

## S4 — a stand-in that answers "unreachable" (2026-12-16)

Incident, not a synthetic scenario: the AB-1 chain passed with the kind catalog stood in as unreachable,
so kind validation was skipped on every step port, and six tests reached the database through a read
whose failure is swallowed. RED: a plant that misspells a step's `output_kind` stayed green (12 passed).
GREEN, with the catalog reading the live kind rows: the same plant is red with
`degraded_reason=kind_not_registered`. Fix commit 0978a00e497a, run by agent `a517c4742e33a3b8e`.
Rule added: chain-tests.md §2, the two lines on a stand-in's answer and on zero refused connections.
No fresh-agent reps were run on the new lines.

## S5 — rows that enter too deep or assert too little (2026-12-16)

Incidents from second readers, no synthetic scenario. WA-4 (commit cfc36149f7cd, reader
`afb4d57b7f753a2d5`): two rows called an inner guard directly, so a caller that stopped calling it stayed
green; one row asserted a value the create had already written. AB-2 (commit cebff040e0c2, reader
`acc63d7641f4ba022`): a plant writing the wrong run id into the keep mark stayed GREEN, 37 passed,
because the rows asserted only that an id was present. Rules added: chain-tests.md §4, entry point and
exact value. No fresh-agent reps were run on the new lines.

## S6 — the writer removed old tests its rows did not cover (2026-12-16)

Incident. Three writers each removed old files on their own plants (commits 9e5ea86d477c, a39d6df9fd87,
06285cd4be1e). Second readers (`afad46cebf17ed197`, `a6bc09c17f6ed33b8`) planted at the callers and five
breaks stayed GREEN: the pipeline no longer measuring the cap, the prove step no longer noting leftovers,
the Action door no longer dropping empty fields, the executor no longer appending the turn note, a variable
reference read as an agent id. Three promises had no row. Four old files were restored. Rule added:
chain-tests.md §7, the reader removes, after a plant at the caller. No fresh-agent reps were run.

## S7 — a slow job with no slow test (2026-12-16)

Incident. The agent-building scope took 115 s for 570 tests with no line over 13 s; setup alone summed to
69 s. Every test rebuilt three or four settings engines in the root conftest, each parsing a 685 KB file.
Parsed once per file version (commit 910f6817453c): 54 to 62 s, same 570 passed, forwards and reversed.
Run by agent `adafe08d43cf7d096`. Rule added: suite-in-ci.md §4 steps 6 and 7. No fresh-agent reps run.

## S8 — a folder no job ran (2026-12-16)

Incident. `aidream/services/runtime/tests` had 40 failing tests of 2,785 and `aidream/testing/tests` 10; no
workflow runs either. Sorted by cause (agents `ad367f0fd13e08c4f`, `a616a0364fee07fd3`, `a30d497eecb804934`,
`afce72c9575c639ac`): 20 hand-made fakes behind a signature change, one swallowing a `TypeError`; 1 real
defect (two standing queues the 31-day backstop would have closed, commit 7371ed44145f); 1 leak of four
process-wide stream hooks; 9 that need the database; 2 shrink-only lists naming files a purge had removed.
Folder green offline: 2,782 passed. Rules added: chain-tests.md §2 (held fakes, `*_live.py`, restore what
you install), suite-in-ci.md §3 (a folder no job runs). No fresh-agent reps run.
