import { afterEach, describe, expect, it, vi } from "vitest";
import type { NativeVaultProviderStatus } from "@/lib/sidecar";

const boundary = vi.hoisted(() => ({
  hostListeners: new Set<(envelope: { session: { user: { id: string } } | null }) => void>(),
  fileImport: vi.fn(async (request: unknown) => ({ echoed: request })),
}));

vi.mock("@/lib/native-vault-auth", () => ({
  subscribeNativeVaultHostEvents: (listener: (envelope: { session: { user: { id: string } } | null }) => void) => {
    boundary.hostListeners.add(listener);
    return () => boundary.hostListeners.delete(listener);
  },
}));
vi.mock("@/lib/native-vault-file-import", () => ({ nativeVaultFileImport: boundary.fileImport }));
vi.mock("@/lib/custodian", () => ({ forgetToken: vi.fn(), getSession: vi.fn(), getToken: vi.fn(), signIn: vi.fn(), subscribeSession: vi.fn() }));
vi.mock("@/lib/app-config", () => ({ getAppRuntimeConfig: () => ({ aidreamServerUrl: "https://server.example" }) }));
vi.mock("@/lib/org/active-org", () => ({
  ACTIVE_ORGANIZATION_CHANGE_EVENT: "test.org-change",
  getActiveOrganizationSnapshot: () => ({ organization: null }),
}));

const events = new EventTarget();
vi.stubGlobal("window", { addEventListener: events.addEventListener.bind(events), removeEventListener: events.removeEventListener.bind(events) });

const { desktopNativeImport, desktopVaultApi, desktopVaultIdentity, nativeProviderStatusOf, subscribePinPrompt, VAULT_PIN } = await import(
  "@/features/vault/host"
);
const custodian = await import("@/lib/custodian");

const status = (patch: Partial<NativeVaultProviderStatus>): NativeVaultProviderStatus => ({
  supported: true,
  artifact: "built",
  os_enablement: "disabled",
  enrollment: "uninitialized",
  signing_profile: "not_verified",
  ready: false,
  message: "",
  state: "",
  last_configured_subject: null,
  enable_action: "available",
  settings_action: "available",
  ...patch,
});

const emitAccount = (id: string | null) => {
  for (const l of boundary.hostListeners) l({ session: id ? { user: { id } } : null });
};

afterEach(() => boundary.hostListeners.clear());

describe("nativeProviderStatusOf", () => {
  it("is unavailable outside the shell, for an unbuilt provider, or with no way to set it up", () => {
    expect(nativeProviderStatusOf(null)).toBe("unavailable");
    expect(nativeProviderStatusOf(status({ supported: false }))).toBe("unavailable");
    expect(nativeProviderStatusOf(status({ artifact: "not_built" }))).toBe("unavailable");
    expect(nativeProviderStatusOf(status({ enable_action: "unavailable", settings_action: "not_supported" }))).toBe("unavailable");
  });
  it("is ready only when macOS reports AutoFill on, otherwise asks for setup", () => {
    expect(nativeProviderStatusOf(status({ os_enablement: "enabled" }))).toBe("ready");
    expect(nativeProviderStatusOf(status({ os_enablement: "disabled" }))).toBe("needs_setup");
    expect(nativeProviderStatusOf(status({ enable_action: "unavailable" }))).toBe("needs_setup");
  });
});

describe("desktopNativeImport", () => {
  it("sends every request to the Tauri importer unchanged", async () => {
    const request = { action: "status" as const, operation_id: "op-1" };
    await expect(desktopNativeImport.request(request)).resolves.toEqual({ echoed: request });
    expect(boundary.fileImport).toHaveBeenCalledWith(request);
  });

  it("fires on an account change or an organization change, never on the first report or the same account", () => {
    const listener = vi.fn();
    const off = desktopNativeImport.subscribe!(listener);
    emitAccount("user-a"); // the replayed current account
    emitAccount("user-a"); // a token refresh for the same person
    expect(listener).not.toHaveBeenCalled();
    emitAccount("user-b");
    expect(listener).toHaveBeenCalledTimes(1);
    emitAccount(null);
    expect(listener).toHaveBeenCalledTimes(2);
    events.dispatchEvent(new Event("test.org-change"));
    expect(listener).toHaveBeenCalledTimes(3);
    off();
    emitAccount("user-c");
    events.dispatchEvent(new Event("test.org-change"));
    expect(listener).toHaveBeenCalledTimes(3);
  });
});

describe("Confirm it's you with the Vault PIN (reveal on @ai-matrx/vault 0.1.55)", () => {
  const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "");
  const JWT = `h.${b64({ sub: "0000a9e7-0000-0000-4000-00000000000a", iat: 1 })}.s`;
  // aidream's rules as this window meets them: the PIN confirm answers a grant, and reveal opens only with it.
  const server = vi.fn(async (url: string, init: RequestInit) => {
    const headers = new Headers(init.headers);
    if (url.endsWith("/vault/step-up/pin/confirm")) {
      expect(headers.get("Authorization")).toBe(`Bearer ${JWT}`);
      const { pin } = JSON.parse(String(init.body)) as { pin: string };
      if (pin !== "4826") return Response.json({ detail: { code: "pin_wrong", message: "That PIN is not right." } }, { status: 403 });
      return Response.json({ grant: "pin-grant-1", expires_in: 1800 });
    }
    if (url.endsWith("/vault/items/item-1/reveal")) {
      if (headers.get("X-Matrx-Step-Up") !== "pin-grant-1")
        return Response.json({ detail: { code: "recent_auth_required", message: "Confirm it's you." } }, { status: 403 });
      return Response.json({ value: "sk-test-made-up" });
    }
    throw new Error(`unexpected ${url}`);
  });
  const reveal = { m: "POST", p: "/vault/items/{item_id}/reveal", d: "aidream", a: "user", o: "exempt", n: "vaultReveal" };

  it("offers the PIN first, asks it in the window's PIN box, and the reveal then shows the value", async () => {
    vi.stubGlobal("fetch", server);
    vi.mocked(custodian.getToken).mockResolvedValue(JWT);
    vi.mocked(custodian.getSession).mockResolvedValue({ signed_in: true } as never);
    const api = desktopVaultApi();
    const send = () => api.call<{ value: string }>(reveal as never, { path: { item_id: "item-1" }, body: { field_key: "api_key" } });

    await expect(send()).rejects.toBeTruthy(); // no grant yet: the server asks for "Confirm it's you"
    expect((await desktopVaultIdentity.account()).providers).toEqual([VAULT_PIN]); // no browser dead end

    const asks: Array<Parameters<Parameters<typeof subscribePinPrompt>[0]>[0]> = [];
    const off = subscribePinPrompt((request) => asks.push(request));
    const confirmed = desktopVaultIdentity.withProvider(VAULT_PIN);
    const box = asks[asks.length - 1]!;
    await expect(box.confirm("1111")).rejects.toThrow("That PIN is not right.");
    await box.confirm("4826");
    box.close(true);
    await expect(confirmed).resolves.toBe("confirmed");
    expect(asks[asks.length - 1]).toBeNull(); // the box closed

    await expect(send()).resolves.toEqual({ value: "sk-test-made-up" });
    off();
  });

  it("closing the PIN box confirms nothing", async () => {
    const asks: Array<Parameters<Parameters<typeof subscribePinPrompt>[0]>[0]> = [];
    const off = subscribePinPrompt((request) => asks.push(request));
    const confirmed = desktopVaultIdentity.withProvider(VAULT_PIN);
    asks[asks.length - 1]!.close(false);
    await expect(confirmed).resolves.toBeUndefined();
    off();
  });
});
