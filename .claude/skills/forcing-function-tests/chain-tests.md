---
type: Reference
title: "forcing-function-tests — writing a chain test"
description: "The recipe for a chain test of a server area: what stays real, what is stood in and where the stand-ins live, the file's shape, admission by planted break, the speed budget, and what the writer reports."
tags: [forcing-function-tests, testing, chain-tests]
timestamp: 2026-12-16T00:00:00Z
---

# Writing a chain test

A chain test walks one promise a person relies on, from the entry call to the store, through our real
code, in a fraction of a second. Read this when you write, extend or review one. Worked examples: the
chains in [AGENT-BUILDING-CHAINS](/operations/real-tests/projects/test-cut/AGENT-BUILDING-CHAINS.md).

## 1. Start from the chain list

1. Open the area's chain list. No list: write one first, in the area's project folder, one entry per
   chain: the sentence a person relies on, the entry call, the rows, the planted breaks (each named by its function, never a line number), and the
   [MUST-NEVER-BREAK](/operations/real-tests/projects/test-cut/MUST-NEVER-BREAK.md) line each break belongs to.
2. A chain already covers the promise: add a row to its table. A new file is for a new promise only.

Done when: your change is one named chain with its plants written down before any test code.

## 2. Real and stood in

| Real, always | Stood in, only these |
|---|---|
| Every function we wrote between the entry call and the store: validators, gates, appliers, routers, reducers, access checks | The model (recorded answers), the database (one store stand-in per store), the network, the clock |

- Stand in at the **manager or store** the code calls, held to the real signatures. A stand-in for a
  function of ours tests the stand-in.
- Check before you run a plant: list every `monkeypatch`, `patch` and injected object in the file. Each
  one is a store, a model call, a network call or a clock. Anything else is replaced with the real code.
- To count calls to a function of ours, wrap it so the real function still runs. A wrapper that returns
  a prepared value is a double.
- **Every double is held to the real signature** (`held_to(real, fake)`, or the check in `wfm_stand_in.py`).
- A read function of ours whose whole body is one database read may be stood in only when no store
  stand-in reaches it; the header says which and why.
- A lookup that is slow to import but is ours stays real. Make the real lookup cheap; record the cost as
  an open line if you cannot.
- A stand-in answers what the live store answers. One that answers "unreachable", empty or an error
  makes the code under test skip its check. Feed it the live rows committed in `db/baseline/system_rows`
  (`baseline_schema.baseline_system_rows`).
- The run reaches no database: `grep -c "refused a live-database connection"` over the run's output is 0.
  A read that fails and is swallowed leaves the test green on the fallback path.
- A fake written inside a test file is wrapped in `held_to(real, fake)`, or replaced by the shared
  stand-in. An unheld fake keeps answering after the real signature changes; the code's `TypeError` is
  swallowed and the test fails for a reason nobody can read, or passes.
- A test that proves what only a database proves (a database function, trigger or policy; real models and
  columns) lives in a `*_live.py` file with the `integration` mark and `unmeasured_on_unreachable` on its
  first database call. Its assertions do not change. Everything else runs offline on the stand-ins.
- Anything a test installs for the whole process (a hook, a factory, a registry) is restored by the fixture
  that installed it. A test that fails only in the full-folder run has a neighbour that left one behind:
  bisect the file list to find it.

Done when: the list of doubles holds only stores, model, network and clock.

## 3. Use the shared stand-ins

All live in `aidream/testing/`. Search there before writing one; extend the one that exists.

| Need | Use |
|---|---|
| Workflow definitions, versions, tags | `memory_definition_store.py` (`workflow_world` fixture in `workflow_authoring/tests/conftest.py`) |
| Agent definitions and versions | `agent_definition_store.py` (`MemoryAgentStore`, `agent_world`), `memory_agent_store.py` |
| A whole agent build | `agent_build_world.py` |
| Triggers | `memory_trigger_store.py` |
| A table's own doors in the records store (read, change approval, archive) | `memory_table_store.py` (`table_world`) |
| Model answers | `recorded_answers.py`, fed from fixtures recorded live |
| Workflow runs: load, claim, release, recovery count | `memory_run_store.py` (`MemoryRunStore`) |
| Installing a store stand-in, checkpoints | `wfm_stand_in.py`, `MemoryCheckpointer` |
| Time passing, retry back-off | `step_clock.py` (`fake_step_clock`) |
| Knobs, tool rows, notices | `offline_reads.py` (`agent_building_reads_offline`) |
| The scheduler's knobs, from the baseline knob rows | `knobs.py` (`graph_knobs_read_from_baseline`) |
| A child process a test waits on (a real boot) | `started_at_collection.py` (`start`, `popen`, `run_last`) |
| Kind validation on step ports, from the live kind rows | `offline_reads.py` (`kind_catalog_read_from_baseline`, after the line above) |
| People, live tests only | `persona.py` |

A new stand-in goes in `aidream/testing/`, one per store, with the check that holds it to the real
signatures (`wfm_stand_in.py` shows how).

## 4. The file

- **Name:** the promise as a sentence: `test_a_workflow_is_published_only_when_every_run_of_it_can_start.py`.
- **Header, first line:** the production change that turns it red and who it hurts. Then each planted
  break that turned it red, with its list line.
- **Body:** one table of rows per entry call; a chain with several entry calls (five Actions of one door) is
  one file with one table each. Every table has at least two rows with different expected results.
- **Values:** from a real use case (SKILL.md §5a). People in an offline chain are fixed ids named for
  their part in the story (the office manager, the front desk), defined once in the area's `conftest.py`;
  the persona factory makes live accounts and is for live tests.
- **Every assertion carries a message, and the message names the harm to a person:** "a person without
  access ran an agent they cannot open", never "expected False" or "does not match".
- **A refusal is asserted by its effect** (nothing written, nothing queued, the row unchanged), then by
  its reason code. Never by the wording of its sentence alone.
- **A row enters where the person's request enters** (the Action, the route handler, the fire front), not
  at the inner function it guards. A row on an inner function stays green when its caller stops calling it.
- **A value the product writes is asserted exactly** (`== RUN_ID`), never as present or truthy. A value
  the earlier step already wrote is changed before the step under test.
- **No state at import time.** Registrations and seeds go in a fixture (`autouse` when every test needs
  it). Run the file alone and with its folder; both green.

- **A census proves it read something:** one row asserts a member you know is in the class (a known
  alias pair, a known Action), so an empty or filtered-out class cannot pass.

Done when: the file runs alone and inside its folder, with the same result, and every other test in the
folder has the result it had without your file.

## 5. Admission

1. Make the copy: `scripts/scratch_tree.sh --link-venv <name> <paths>`. A server test needs `aidream db
   research common config scripts conftest.py pyproject.toml`. A plant that goes red on a missing import means the copy is
   short a folder: add the folder and run the plant again. Keep helper scripts in a subfolder of your own. The copy is made from the last commit: copy your
   uncommitted files into it by hand. A plant inside `packages/` needs that package copied too and
   `PYTHONPATH` pointed at the copy, because the installed package points at the checkout. Plants run there, through
   `plant.py`, one per command.
   A plant on the list that cannot exist in the code (it would crash, not misbehave) is replaced by the
   nearest break that produces the same harm, and the report says which and why.
2. Run every plant on the chain list. For each, copy the red message into your report word for word.
3. A red counts when it is your assertion, naming the harm. An import error, a timeout or a different
   assertion is not a red: fix the test and run the plant again.
4. A plant that stays green: add the row that catches it.
5. Run the gut check (SKILL.md §3) once per chain.

Done when: every plant has a quoted red message from a harm-naming assertion.

## 6. Speed

1. Run `pytest <file> -q --durations=10`.
2. Each row finishes well under a second. A row over one second gets a cause and a fix before the file
   is offered. The first row's setup carries the file's imports: judge it by running the file inside its
   folder, where that cost is shared. Import the entry modules at the top of the file, so no row pays for them.
3. A test waits only on the condition it needs. Time passes through `fake_step_clock`. A wait that can
   only end at its limit is a defect: fix the wait in the product, not the limit in the test.
4. The run reaches no database. When a test did, pytest ends with a list headed `fake the DB call, or mark
   the test @pytest.mark.integration`: stand in the store each listed test reached.

Done when: `--durations` shows no row over a second and the run reached no database.

## 7. The tests it replaces

Remove an old test only when its chain is on main and every behavior it guarded is a row somewhere.
List what no chain covers; those tests stay.

The writer of the rows does not remove the old test. A second reader removes it, after:
1. listing each promise of the old test beside the row that covers it;
2. planting one break per new group of rows at the **caller** of the guarded function (delete the call),
   and seeing red. A plant inside the guarded function does not show the row enters where the request does.

## 8. Who does what

- The writer never wrote the code under test (SKILL.md §8c). The builder of a fix hands the test to
  another agent, with the behavior to prove and the plants to run.
- A second reader runs one plant per chain before it is accepted.
- A product defect the chain exposes is recorded as an open line in the area's project, with the row
  that shows it. The row asserts the correct behavior; it is never written to match the defect.

## 9. Report

REQUIRED in every chain writer's report:

1. Every double in the file and what it replaces.
2. Each plant and its red message, quoted.
3. The `--durations` top five and the file's total.
4. What the chain does not cover.
5. Product defects found.
6. What you could not verify.
