// The generated-operation client for an engine origin the caller already holds
// (and, optionally, the bearer token it already holds) — for code that is
// handed an `engineUrl` instead of going through the `engine` singleton
// (windows, hooks keyed on a discovered URL, the first-run screen).
// The singleton's own client, with the signed-out fence and re-ask, is
// `engine.api`.

import { createApi, type Api, type ApiStream, type SseEvent } from "@ai-matrx/api";

export function engineApiAt(engineUrl: string, accessToken?: string | null): Api {
  return createApi({
    environment: "localhost",
    resolveBaseUrl: () => engineUrl,
    retryAttempts: 1,
    ...(accessToken ? { credentials: { kind: "user" as const, accessToken } } : {}),
  });
}


/**
 * Follow one engine SSE stream opened by a generated operation (which sends
 * the bearer as an Authorization header — never `EventSource(url?token=)`,
 * CASA AL1 2.1.1). Delivers each unnamed (`message`) frame's data, the frames
 * `EventSource.onmessage` used to get. `onDrop` fires once when the stream
 * ends or fails without the caller closing it; reconnect policy stays with
 * the caller. Returns the close function.
 */
export function followEngineSse(
  open: (signal: AbortSignal) => Promise<ApiStream<SseEvent>>,
  handlers: { onMessage: (data: string) => void; onOpen?: () => void; onDrop?: () => void },
): () => void {
  const abort = new AbortController();
  void (async () => {
    try {
      const stream = await open(abort.signal);
      if (abort.signal.aborted) return;
      handlers.onOpen?.();
      for await (const frame of stream) {
        if (abort.signal.aborted) return;
        if (frame.data === null) continue;
        if (frame.event && frame.event !== "message") continue;
        handlers.onMessage(frame.data);
      }
    } catch {
      // Reported through onDrop below.
    }
    if (!abort.signal.aborted) handlers.onDrop?.();
  })();
  return () => abort.abort();
}
