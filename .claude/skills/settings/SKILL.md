---
name: settings
subject: account/settings
type: Skill
title: "settings — read, add, write or give a value to a setting"
description: "How to read, add, write or scope a setting in any language. Use when code needs a limit, threshold, mode, timeout, default or per-organization or per-user choice, when adding or reading a setting or knob, or when tempted to write a constant, env var, localStorage key or timer for one."
tags: [settings, knobs, configuration, how-to]
timestamp: 2026-11-29T00:00:00Z
---

<!-- SYNCED COPY — do not edit here.
     Canonical: common-docs/skills/settings/SKILL.md
     This file is distributed to every consuming repo by
     common-docs/meta/scripts/sync_skills.py. Edit the canonical, run the
     sync, and commit each repo. Edits made here are overwritten and lost. -->

# settings — one rule, one how-to

**The rule.** A value an organization, a person or the platform might want different is a setting: one row in the register (`platform.feature_knob`), read through the settings package of your language. The register holds the only default. Never a constant, an env var, a private store or a timer for it.

The contract (verbs, shapes, the lookup, the levels): [CONTRACT](/systems/account/settings/projects/unified-settings-platform/CONTRACT.md). The decisions behind it: [DECISIONS](/systems/account/settings/projects/unified-settings-platform/DECISIONS.md). The law on limits: [limits are knobs](/policies/limits-are-knobs-agents-set-them.md). The system: [settings](/systems/account/settings/FEATURE.md). Signatures live in the contract; copy none from here.

## 1. Pick the language's one import

| Where your code runs | Package | Contract section |
|---|---|---|
| Web, desktop, extension, other TypeScript apps | `@ai-matrx/settings` (`apps/shared/settings`) | §8.3 |
| Server and every Python package | `matrx_settings` (`packages/matrx-settings`) | §8.4 |
| iOS | `MatrxSettings` (`mobile/shared/ios/Kit`) | §8.5 |
| Android | `com.aimatrx.kit.settings` (`mobile/shared/android/settings`) | §8.6 |

Read each package's own doc beside its code for how to call it. The old readers (`lib/scoped-config`, `lib/knobs`, `@ai-matrx/data/knobs`, `aidream.services.feature_knobs`, `matrx_utils.knob_fallback`, per-package `knobs.py`) are retired: [CONTRACT §8.7](/systems/account/settings/projects/unified-settings-platform/CONTRACT.md) maps each to its replacement.

## 2. Read a setting

1. Find the key in the generated keys of your package. A key that is not there is a type error, which is the signal to add it (section 3).
2. Read it with the package's read verb. React code uses the hook; code outside React uses the accessor, and its awaited read when it waits for the value (never a wait for ready followed by a plain read); Python awaits `read`. Give the organization or user the value is for when the setting is overridable at that level.
3. Pass no default. A value not yet loaded answers from the defaults shipped in the package.

Done when: the key is a generated one, no `??`, `or`, `declared_default=` or constant sits beside the read, and no timer wraps it.

## 3. Add a setting

1. Add a register row (feature, key, type, default, range, `basis`, `review_due`, and `overridable_by`: `'{}'` unless a level should change it). Skill `database-changes` and [feature knobs](/systems/platform/feature-knobs/FEATURE.md) hold the row's rules.
   Write `basis`, `reason` and `set_by` with roles, never a person's name: "the owner has not reviewed this number", not "Arman ..." (law 18; `scripts/check_audience_neutral_live.py --live` flags names in knob rows).
2. Regenerate the keys and shipped defaults with the codegen command named in [CONTRACT §8.1](/systems/account/settings/projects/unified-settings-platform/CONTRACT.md). Never edit a generated file.
3. Read it as in section 2. Delete the constant you were about to write.
4. If a person or organization may change it, it needs a place on a settings screen, never a one-off control.

Done when: the generated keys list it and the read type-checks in every language that reads it.

## 4. Write a setting

Writes go through the package's write, clear and lock verbs, which call the one database door. Never write the override tables, a `settings` jsonb column or a preferences slice for a governed value.

## 5. A value for one thing

A value that belongs to an app, page, meeting, inbox, agent or site is a scope value on the same key: pass the target to the read and the write. It is not a new key per record and not a column on the record. Per-record configuration and remembered state (last tab, panel size) are not settings: [CONTRACT §2](/systems/account/settings/projects/unified-settings-platform/CONTRACT.md).

## 6. Never

| Never | Instead |
|---|---|
| A default at the call site (`?? 30`, `declared_default=30`, `*_MIRROR`) | Seed the register row; the register is the only default |
| A `CAPS` constant, env var or flag for a threshold, mode or limit | A register row |
| `setInterval`, a TTL or polling for settings | The package refreshes on app open and return; instant keys arrive by push |
| `localStorage`, a slice or a table of your own for a governed value | The package's storage adapter |
| Your own copy of the lookup or a `knob_*` / `settings_*` database call outside the packages | The package verbs |
| Showing `settings_screen` data outside the package's UI | The package's settings screen component |

## 7. What steers you

Nothing here blocks a commit, push, build or release. You are steered by type errors on a wrong key, lint errors in the editor for the retired imports and the patterns above, a notice when you edit a file that has one, and a scheduled review of the logged violations. A lint rule that needs the TypeScript package, and the Python `banned-api` entries, arrive when those packages land. Swift and Kotlin have no linter configured in `mobile/`: the generated keys' type errors are the guard there.
