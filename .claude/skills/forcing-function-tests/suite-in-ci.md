---
type: Reference
title: "forcing-function-tests — a suite's job and its failures"
description: "How a test suite runs in CI and where its failures go: one process per area, logs the Self-healing feed reads, the three endings of a red test, and how to find a slow job's real cost."
tags: [forcing-function-tests, testing, ci, self-healing]
timestamp: 2026-12-16T00:00:00Z
---

# A suite's job and its failures

Read this when you add or change a CI job that runs tests, move tests between jobs, or handle a test
that went red on main. Cost rules for any workflow edit: the `ci-spend` skill.

## 1. The job

- **One pytest process per area.** List every path of the area in one command.
- **Flags:** `-q -ra --durations=15 -p no:cacheprovider`, output teed to `<scope>.log`, the logs
  uploaded as one artifact. `.github/workflows/agent-building-tests.yml` is the model.
- **It reports; it never blocks** a commit, push or release.
- **Live-database tests sit in their own scope** and hold only what the live database alone can prove.

Done when: one run uploads one log per scope, each ending in pytest's result line.

## 2. Every failure has a home

A suite joins the Self-healing feed before its job is turned on:

1. Add one `Suite(workflow=…, artifact=…)` row to `SUITES` in
   `aidream/services/platform_repair/failing_tests.py`. The feed files one item per failing test, counts
   its runs, and closes it when the test passes on main again.
2. Renaming a scope or its log: add the old name to `SCOPE_RENAMES` in the same change, so open items
   filed under the old name can still close.
3. The owner is texted when an item has failed `failing_test_daily_runs` runs and stayed open
   `failing_test_owner_hours` hours (settings, `platform_repair`).

Mechanics: [platform_repair FEATURE.md](../../../aidream/services/platform_repair/FEATURE.md).

Done when: a planted failing test on a branch of the job produces one item, and removing it closes the item.

## 3. A test is red on main

Its item ends exactly one of three ways:

| Ending | When | Who |
|---|---|---|
| Code fixed | The test is right; the product broke | Whoever fixes it, with the `Escape:` line (SKILL.md §8b) |
| Test fixed or removed | The test is wrong, stale or guards nothing | An agent that did not write it, with the reason in the commit |
| Recorded decision | Neither is possible now | Arman, in the item |

Skipping, `xfail`, raising a limit or loosening an assertion is none of the three.

A folder no job runs goes red unseen. Before trusting a folder, run all of it once offline. For each red,
run it with the day's changes reversed in a scratch copy to learn whether it was red before; then sort it:
the product broke the promise (fix the product); the test's fake drifted from a changed signature (move it
to the shared stand-in); it fails only beside other files (a leak); it needs the database (`*_live.py`).
A list that only shrinks and names many stale files at once: check the files are gone from `origin/main`
before deleting the lines; the scan may be what broke.

## 4. The job is slow

1. Open the newest run's logs and read `slowest 15 durations`.
2. Take the largest line. Find why that test takes that long: read the code it waits on.
3. Fix that cause where it starts. When the product is what is slow, the fix is in the product and the
   test proves it.
4. Run the job once (`workflow_dispatch` with `requested_by`) and read the listing again.
5. Tune process start-up only when the listing shows no single line above a few seconds.
6. When many rows each show a setup near the same size and no line stands out, the cost is one fixture
   every test pays. Run with `--durations=0`, total setup per file, and profile one setup: read which
   fixture in the root `conftest.py` or `aidream/testing/` does the work, and make it pay once
   (parse once, hand each test a copy).
7. A boot a file needs in another process starts when the file is collected and is waited for by its
   fixture, so its time overlaps the tests before it.

Done when: the listing from a run on main shows the line gone.
