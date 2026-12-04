/** @vitest-environment jsdom */
/**
 * The Vault PIN box: it has the focus when it opens, a wrong PIN shows the server's words and keeps it
 * open, and the right PIN closes it as confirmed.
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

const listeners = vi.hoisted(() => new Set<(request: unknown) => void>());
vi.mock("@/features/vault/host", () => ({
  subscribePinPrompt: (listener: (request: unknown) => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
}));

const { VaultPinPrompt } = await import("@/features/vault/VaultPinPrompt");
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const tick = () => act(async () => void (await new Promise((r) => setTimeout(r, 0))));

function type(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  setter.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("VaultPinPrompt", () => {
  it("opens with the focus in the PIN box, shows a refusal, and closes confirmed on the right PIN", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => root.render(<VaultPinPrompt />));

    const close = vi.fn();
    const confirm = vi.fn(async (pin: string) => {
      if (pin !== "4826") throw new Error("That PIN is not right.");
    });
    await act(async () => {
      for (const l of listeners) l({ confirm, close });
    });
    await tick();

    const input = document.querySelector<HTMLInputElement>('input[aria-label="Vault PIN"]')!;
    expect(input).toBeTruthy();
    expect(document.activeElement).toBe(input);

    await act(async () => type(input, "1111"));
    await act(async () => input.form!.requestSubmit());
    await tick();
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("That PIN is not right.");
    expect(close).not.toHaveBeenCalled();

    await act(async () => type(input, "4826"));
    await act(async () => input.form!.requestSubmit());
    await tick();
    expect(confirm).toHaveBeenLastCalledWith("4826");
    expect(close).toHaveBeenCalledWith(true);
    await act(async () => root.unmount());
  });
});
