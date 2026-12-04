/**
 * The Vault PIN box the window's "Confirm it's you" opens (`host.ts` → "Continue with Vault PIN").
 * The PIN box has the focus when it opens; a wrong PIN shows the server's words and stays open.
 */

import { useEffect, useRef, useState } from "react";
import { BasicInput as Input, Button } from "@ai-matrx/design-system";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { subscribePinPrompt, type PinPromptRequest } from "@/features/vault/host";

export function VaultPinPrompt() {
  const [request, setRequest] = useState<PinPromptRequest | null>(null);
  const [pin, setPin] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(
    () =>
      subscribePinPrompt((next) => {
        setRequest(next);
        setPin("");
        setError(null);
        setBusy(false);
      }),
    [],
  );

  const submit = async () => {
    if (!request || !pin.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      await request.confirm(pin);
      request.close(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That did not work. Try again.");
      setPin("");
      setBusy(false);
      input.current?.focus();
    }
  };

  return (
    <Dialog open={request !== null} onOpenChange={(open) => (open ? undefined : request?.close(false))}>
      <DialogContent
        size="sm"
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          input.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>Enter your Vault PIN</DialogTitle>
          <DialogDescription>Shows your secrets for 30 minutes.</DialogDescription>
        </DialogHeader>
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <Input
            ref={input}
            className="min-w-0 flex-1"
            type="password"
            inputMode="numeric"
            autoComplete="off"
            placeholder="Vault PIN"
            aria-label="Vault PIN"
            value={pin}
            onChange={(e) => setPin(e.target.value)}
            autoFocus
          />
          <Button variant="primary" type="submit" disabled={busy || !pin.trim()}>
            {busy ? "Checking…" : "Confirm"}
          </Button>
        </form>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
