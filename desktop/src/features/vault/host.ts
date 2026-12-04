/**
 * Matrx Local's host for `@ai-matrx/vault`: the Vault workspace over this app's own identity.
 *
 * - `api`: the generated client at the remote-config aidream address, carrying the custodian's
 *   short-lived token and the window's organization (`active-org.ts`, the only store).
 * - `userState` / `platformDoor`: the ONE token-only Supabase client (`lib/supabase.ts`).
 * - `identity`: "Confirm it's you" with the person's Vault PIN (the one way the server takes for a
 *   reveal, aidream DECISIONS 52/83): `confirmVaultPin` trades it at `/vault/step-up/pin/confirm`
 *   for a 30-minute grant that `api` sends as `X-Matrx-Step-Up` on every Vault call. The browser
 *   sign-in stays as the second offer. This process holds no refresh token and `supabase.auth`
 *   throws by construction (D17), so the password and email-code paths cannot exist here.
 *   Stopgap until Matrx Local builds `apps/shared/vault` from source and gets its PIN dialog.
 * - `nativeImport`: the Tauri passkey importer (`native_vault_file_import`); the file chooser,
 *   parsing and keys stay native, the panel only ever sees counts and titles.
 * - `nativeProvider`: the macOS AutoFill provider's state; its setup lives in Settings → Vault.
 *
 * No `passkeys` door: approving a browser with a passkey needs an `aimatrx.com` page, and this
 * webview is not one — the package hides that action when the door is absent.
 */

import { createApi, type Api } from "@ai-matrx/api";
import type { IdentityAccount, VaultHostCapabilities, VaultIdentity } from "@ai-matrx/vault";
import { getAppRuntimeConfig } from "@/lib/app-config";
import { forgetToken, getSession, getToken, signIn, subscribeSession, type SessionSnapshot } from "@/lib/custodian";
import { nativeVaultFileImport } from "@/lib/native-vault-file-import";
import { subscribeNativeVaultHostEvents } from "@/lib/native-vault-auth";
import { ACTIVE_ORGANIZATION_CHANGE_EVENT, getActiveOrganizationSnapshot } from "@/lib/org/active-org";
import type { NativeVaultProviderStatus } from "@/lib/sidecar";

type NativeImportBridge = NonNullable<VaultHostCapabilities["nativeImport"]>;
type NativeProvider = NonNullable<VaultHostCapabilities["nativeProvider"]>;

let vaultApi: Api | null = null;

/** The aidream client the Vault reads and writes through (one per window). */
export function desktopVaultApi(): Api {
  vaultApi ??= createApi({
    resolveBaseUrl: (deployment) => (deployment === "aidream" ? getAppRuntimeConfig().aidreamServerUrl : undefined),
    credentials: async () => {
      const accessToken = await getToken();
      return accessToken ? { kind: "user" as const, accessToken } : null;
    },
    organizationId: () => getActiveOrganizationSnapshot().organization?.id ?? null,
    refreshCredentials: async () => {
      forgetToken();
      return (await getToken()) !== null;
    },
    headers: async () => {
      const grant = currentPinGrant(claimsOf(await getToken()).sub ?? null);
      return grant ? { [STEP_UP_HEADER]: grant } : {};
    },
  });
  return vaultApi;
}

// ── The Vault PIN ────────────────────────────────────────────────────────────

const STEP_UP_HEADER = "X-Matrx-Step-Up";
/** The PIN's grant for this window, kept in memory only, for the signed-in person it was made for. */
let pinGrant: { grant: string; until: number; userId: string } | null = null;

/** The live PIN grant of the person signed in now, or null. */
export function currentPinGrant(userId?: string | null): string | null {
  if (!pinGrant || pinGrant.until <= Date.now()) return null;
  if (userId !== undefined && userId !== pinGrant.userId) return null;
  return pinGrant.grant;
}

/** The server's own words for a refusal (`detail.message`), else a plain fallback. */
async function refusalWords(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    const detail = body.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (detail && typeof detail === "object") {
      const { message, user_message } = detail as { message?: unknown; user_message?: unknown };
      for (const words of [user_message, message]) if (typeof words === "string" && words.trim()) return words;
    }
  } catch {
    // not JSON: the fallback below
  }
  return response.status === 401 ? "You are signed out. Sign in again." : "That did not work. Try again.";
}

/** Confirms the Vault PIN with the server and keeps its grant. Throws the server's words when it is refused. */
export async function confirmVaultPin(pin: string): Promise<void> {
  const token = await getToken();
  const userId = claimsOf(token).sub;
  if (!token || !userId) throw new Error("You are signed out. Sign in again.");
  const headers: Record<string, string> = { "Content-Type": "application/json", Authorization: `Bearer ${token}` };
  const organizationId = getActiveOrganizationSnapshot().organization?.id;
  if (organizationId) headers["X-Organization-Id"] = organizationId;
  let response: Response;
  try {
    response = await fetch(`${getAppRuntimeConfig().aidreamServerUrl}/vault/step-up/pin/confirm`, {
      method: "POST",
      headers,
      body: JSON.stringify({ pin: pin.trim() }),
    });
  } catch {
    throw new Error("Can't reach AI Matrx. Check your connection and try again.");
  }
  if (!response.ok) throw new Error(await refusalWords(response));
  const out = (await response.json()) as { grant?: unknown; expires_in?: unknown };
  if (typeof out.grant !== "string") throw new Error("The Vault did not confirm your PIN. Try again.");
  const seconds = typeof out.expires_in === "number" ? out.expires_in : 0;
  pinGrant = { grant: out.grant, until: Date.now() + Math.max(0, seconds - 30) * 1000, userId };
}

/** One open PIN box: `confirm` checks a PIN (throws the words to show), `close` ends it. */
export interface PinPromptRequest {
  confirm(pin: string): Promise<void>;
  close(confirmed: boolean): void;
}
type PinPromptListener = (request: PinPromptRequest | null) => void;
const pinPromptListeners = new Set<PinPromptListener>();

/** The window's PIN box (`VaultPinPrompt`) listens here. */
export function subscribePinPrompt(listener: PinPromptListener): () => void {
  pinPromptListeners.add(listener);
  return () => pinPromptListeners.delete(listener);
}

/** Opens the PIN box; true once the PIN is confirmed, false when the person closes it. */
function askVaultPin(): Promise<boolean> {
  if (pinPromptListeners.size === 0) return Promise.reject(new Error("The PIN box is not ready. Try again."));
  return new Promise<boolean>((resolve) => {
    const request: PinPromptRequest = {
      confirm: confirmVaultPin,
      close(confirmed) {
        for (const listener of pinPromptListeners) listener(null);
        resolve(confirmed);
      },
    };
    for (const listener of pinPromptListeners) listener(request);
  });
}

// ── Confirm it's you ─────────────────────────────────────────────────────────

interface TokenClaims {
  sub?: string;
  iat?: number;
  email?: string;
  app_metadata?: { provider?: string; providers?: string[] };
}

function claimsOf(token: string | null): TokenClaims {
  const payload = token?.split(".")[1];
  if (!payload) return {};
  try {
    return JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))) as TokenClaims;
  } catch {
    return {};
  }
}

/** How long a browser sign-in may take before the dialog stops waiting for it. */
const FRESH_SIGN_IN_WAIT_MS = 5 * 60_000;
const SAME_PERSON = "That signed in a different account. Use the account this vault belongs to.";

/**
 * Resolves once the daemon holds a token for `userId` issued after `issuedAfter`. The cached token
 * is dropped only when the daemon's session actually moved (`since`), so other requests in this
 * window are never starved while the person is in the browser.
 */
function waitForFreshToken(userId: string, issuedAfter: number, sinceBefore: string | null): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      clearInterval(poll);
      off();
      if (error) reject(error);
      else resolve();
    };
    const check = async (snapshot?: SessionSnapshot) => {
      const now = snapshot ?? (await getSession());
      if (settled || !now.signed_in || now.since === sinceBefore) return;
      forgetToken();
      const claims = claimsOf(await getToken());
      if (!claims.sub) return;
      if (claims.sub !== userId) finish(new Error(SAME_PERSON));
      else if ((claims.iat ?? 0) > issuedAfter) finish();
    };
    const off = subscribeSession((snapshot) => void check(snapshot));
    // A slow poll covers a re-grant the event stream never names.
    const poll = setInterval(() => void check(), 3_000);
    const timer = setTimeout(() => finish(new Error("The browser sign-in did not finish. Try again.")), FRESH_SIGN_IN_WAIT_MS);
  });
}

/** The browser sign-in (the dialog labels it "Continue with Browser"). */
const BROWSER = "browser";
/** The Vault PIN, offered first (the dialog labels a provider by its name: "Continue with Vault PIN"). */
export const VAULT_PIN = "Vault PIN";

export const desktopVaultIdentity: VaultIdentity = {
  async account(): Promise<IdentityAccount> {
    const session = await getSession();
    if (!session.signed_in) throw new Error("You are signed out. Sign in again.");
    // `email: null` keeps the email-code offer off: this process cannot hold the session it makes.
    return { email: null, providers: [VAULT_PIN, BROWSER], hasPassword: false };
  },
  async withProvider(provider) {
    if (provider === VAULT_PIN) return (await askVaultPin()) ? ("confirmed" as const) : undefined;
    const claims = claimsOf(await getToken());
    if (!claims.sub) throw new Error("You are signed out. Sign in again.");
    const before = await getSession();
    const fresh = waitForFreshToken(claims.sub, claims.iat ?? 0, before.since);
    await signIn();
    await fresh;
    // Confirmed in place: the gate closes and reruns the refused call (else it asks forever).
    return "confirmed" as const;
  },
  withPassword() {
    return Promise.reject(new Error("Confirm in your browser instead."));
  },
  sendEmailCode() {
    return Promise.reject(new Error("Confirm in your browser instead."));
  },
  withEmailCode() {
    return Promise.reject(new Error("Confirm in your browser instead."));
  },
};

// ── Native passkey import ────────────────────────────────────────────────────

export const desktopNativeImport: NativeImportBridge = {
  request: (request) => nativeVaultFileImport(request),
  /** Fires when the signed-in account or this window's organization changes. */
  subscribe(listener) {
    let subject: string | null | undefined;
    const offAccount = subscribeNativeVaultHostEvents((envelope) => {
      const next = envelope.session?.user.id ?? null;
      if (subject !== undefined && next !== subject) listener();
      subject = next;
    });
    window.addEventListener(ACTIVE_ORGANIZATION_CHANGE_EVENT, listener);
    return () => {
      offAccount();
      window.removeEventListener(ACTIVE_ORGANIZATION_CHANGE_EVENT, listener);
    };
  },
};

// ── macOS AutoFill provider ──────────────────────────────────────────────────

/** The provider's state as the Vault shows it; `null` = this is not the desktop shell or it could not answer. */
export function nativeProviderStatusOf(status: NativeVaultProviderStatus | null): NativeProvider["status"] {
  if (!status || !status.supported || status.artifact !== "built") return "unavailable";
  if (status.os_enablement === "enabled") return "ready";
  return status.enable_action === "available" || status.settings_action === "available" ? "needs_setup" : "unavailable";
}
