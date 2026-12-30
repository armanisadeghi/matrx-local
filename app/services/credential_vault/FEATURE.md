# FEATURE — Credential Vault consumer

Scope: `app/services/credential_vault/*`, the Vault tier inside
`app/services/ai/key_manager.py`, and the `/settings/api-keys/vault*` routes.

**Not** `app/services/media_vault` — that is the local, password-locked media
store. Different system, no overlap. Only the name is similar.

## What this is

The platform has ONE credential system: `users.credential_items` +
`users.user_secrets`, served by aidream at `{BACKEND}/api/vault/*` and
authorized by a real user JWT. matrx-local is a **consumer** of it, so a key
the user saved once — in the web app, the Chrome extension, or here — is
available everywhere.

**Consumer only.** This repo never writes to the vault, never holds a vault
encryption key, and never sees a `sealed` value (the server refuses to release
one). Cross-repo plan:
`/Users/armanisadeghi/code/common-docs/systems/account/vault-secrets/projects/credential-sharing-browser-login/REGISTER.md`;
foundation: `.../projects/unified-credential-vault/PLAN.md`.

**Picking this up cold?**
`/Users/armanisadeghi/code/common-docs/systems/account/vault-secrets/projects/credential-sharing-browser-login/REGISTER.md` —
vision, gap analysis, cross-repo architecture, next steps, and landmines. Start there.

## THE RESOLUTION ORDER

Decided in exactly one place — `app/services/ai/key_manager.py`. When any part
of the app needs a provider API key:

1. **Local key store** (`ApiKeysRepo` → `_user_keys`) — the user's own key
   saved on THIS machine. Offline-first; works with no network and no session.
2. **Credential Vault** (`_vault_keys`) — released by aidream for the
   signed-in user. Fills gaps ONLY, and only for `NOT_AI_PROVIDERS`
   (`provider_grants.py`: Brave, Civitai, Hugging Face). A key saved in a vault
   says nothing about AI (owner ruling 2026-12-23; aidream's switch is
   `ai.own_keys`), so an AI provider's Vault key is never asked for. The person
   copies it here on purpose (`/settings/api-keys/vault/import`); then it is tier 1.
3. **`.env` / shell** — developer-only (CLAUDE.md § Security posture rule 1);
   matrx-ai falls through to `os.environ` when the resolver returns None.

**Additive, never a replacement.** `ApiKeysRepo` and the whole
`/settings/api-keys/*` surface are untouched and remain the offline path. A
Vault value can never shadow a local key. Deleting a local key hands the
provider back to the Vault tier (and re-injects the env alias) rather than
leaving the resolver and the env shim disagreeing.

Because the order lives in `key_manager`, `get_cached_user_keys()` returns the
**effective** snapshot, so every existing consumer — scraper (Brave),
media-gen (Civitai / Hugging Face), key validation, `/chat/ai-status` — reads
the same answer. `get_local_user_keys()` is the
"saved here" view; `get_vault_key_origins()` names the item behind each
Vault-supplied key.

## Invariants

- **Unavailable is a STATE, not an error** (CLAUDE.md § Security posture rule
  3). No session, no server URL, offline, or denied all come back as a
  `VaultProviderSnapshot.state` with a user-facing message; every
  `/settings/api-keys/vault*` route answers 200 with that state.
- **Never a second HTTP client or auth path.** Transport is
  `app.services.aidream.client.get_aidream_client()`; identity is
  `app.services.scraper.auth_helper.get_active_user_token()` (the repo's one
  "signed-in user's JWT for a background call" helper — it lives under
  `scraper/` for historical reasons and has no scraper dependency).
- **Our secrets never exist on the client.** These calls read the USER's own
  credentials with the USER's own session. No service-role key, no signing
  secret, no dev-owned provider key may ever appear here.
- **Provider identity is looked up, never guessed.** An item matches a local
  provider by its vault `provider_key` (e.g. `anthropic`) or by a field's
  `env_key` alias, resolved through `provider_grants.ENV_VAR_TO_PROVIDER` (the
  ONE canonical env→provider index, shared with `key_manager`) and, underneath
  it, the `api_key_provider` Remote Catalog — the SAME alias table the .env
  bulk import uses. One alias list, both import paths; never a second
  hand-maintained one.
- **The wrong field is worse than no field.** The vault groups unrelated
  credentials under one provider slug (a Google Analytics service-account JSON
  is also `provider_key=google`). A field is only used when it carries one of
  the provider's own env aliases, or a conventional single-secret name, or is
  the item's lone field with no foreign alias. Otherwise the item is skipped.
- **Only what is needed is decrypted.** `refresh_vault_keys()` resolves
  plaintext only for `NOT_AI_PROVIDERS` with no local key. A secret the desktop already
  owns is never fetched again.
- **The person's own items only.** `principal_type=user`. Organization-owned items are
  deliberately not pulled onto a personal machine — that is a sharing decision
  nobody made here.
- **The Vault tier is never stale.** An unavailable vault DISCARDS the previous
  Vault values instead of keeping them, so the resolver can never serve a key
  the session no longer has. Sign-out clears the tier; local keys survive.
- **Loud recovery.** `/vault/resolve` is all-or-nothing server-side; the
  predictable denials (`sealed`, `revealable` without `can_reveal`) are
  filtered client-side, and a batch failure falls back to per-ref resolution
  with a WARN. That warning means a denial we did not model — investigate it.

## Entry points

| Where | What |
|---|---|
| `client.py` | The four calls: `list_user_items` / `get_item` / `reveal` / `resolve`. Raises `VaultUnavailable(state, message)`. Every call sends `X-Organization-Id` — aidream's vault router requires it (fail-closed org-context backstop; missing header = HTTP 422, the 2026-08-30 startup symptom). The value comes from the ONE resolver (`aidream.organization.resolve_active_organization_id`): what the user SET on this Mac, then a sole active membership, otherwise HOLD and ask (Arman, 2026-09-19 — there is no saved-default rung and no owner-or-oldest guess). Nothing set but memberships exist = the `organization_required` STATE, which says "waiting for you to choose an organization" and carries the one-click picker; no membership at all = the `no_organization` STATE. Both are STATES with a prompt, never errors. |
| `provider_keys.py` | Item → provider matching (`build_candidates`), `fetch_provider_snapshot`, `resolve_one`. |
| `key_manager.refresh_vault_keys()` | Populates tier 2. Startup (fire-and-forget), sign-in (`POST /auth/token`), and the refresh route. |
| `key_manager.clear_vault_keys()` | Sign-out (`DELETE /auth/token`). |

> **Correction (2026-09-15, lane CS-18):** `POST /auth/token` and `DELETE /auth/token`
> were removed in the FS-C5b custody cutover (commit 7faafcff2); sign-in and sign-out
> now flow through the sync daemon's session grant (`app/services/session_freshness.py`),
> and these two rows' real triggers need re-establishing by whoever next owns this file.
| `GET /settings/api-keys` | Adds `source: local\|vault\|none` and `vault_item_name`. `configured` still means "saved locally" and still drives Remove. |
| `GET /settings/api-keys/vault` | Which Vault credentials map to AI providers (metadata only). |
| `POST /settings/api-keys/vault/refresh` | Re-read and re-activate now. |
| `POST /settings/api-keys/vault/import` | Copy ONE Vault value into the local store, so it also works offline. |
| `desktop/src/pages/Settings.tsx` | The API Keys tab: an "AI Matrx Vault" card listing available credentials, and a "From Vault" badge naming the item on each provider row. |

## Known gaps

- **Four local providers have no vault `credential_definition`:** `brave`,
  `cerebras`, `civitai`, `fastino`. The user cannot store those in the vault at
  all, so they can never arrive here. Fixing it is an aidream catalog change
  (`aidream/services/catalogs/seeds/credential_definitions.json`), not a
  matrx-local one. The eight overlapping providers already agree on slug AND
  env alias — nothing needs renaming on either side.
- **MXL-D-073** — the LIVE `api_key_provider` catalog is missing its `brave`
  row (12 live vs 13 compiled), so a Brave key stored in the vault as
  `BRAVE_SEARCH_API_KEY` still will not match until that row is added.
- **The engine's own Vault key** (`engine_key.py`, aidream DECISIONS 71 and
  100). aidream opens a `revealable` field (every API key) only for a step-up
  grant, and this engine has nobody at a keyboard. The first resolve that needs
  it registers this computer's P-256 key on Matrx Local's live sign-in
  (`/vault/step-up/devices`, no PIN: owner ruling 2026-12-04, the PIN is only
  for showing a secret to a person); every resolve then signs a server
  challenge for a grant that opens `/vault/resolve` only. A new sign-in here
  re-binds the same key; a key removed in the Vault's device list ("Matrx
  Local") is replaced by a new one; an ended sign-in registers nothing. The
  engine keeps the Vault's last refusal for that sign-in (`refusal_for`), and
  `fetch_provider_snapshot` then returns that state, never `ready`, with the
  person's next step ("Sign out of Matrx Local and sign in again."), so the
  Settings card shows why Vault keys are not used; a later success clears it. The private key is stored encrypted
  (`secret_store.protect`) in `DATA_DIR/vault_engine_key.json` (0600). Tests:
  `tests/unit/test_credential_vault_engine_key.py`.

## Change log

- 2026-07-26 — Built: vault client, provider matching, the Vault tier in
  `key_manager`, three settings routes, and the API Keys tab UI.
