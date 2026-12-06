// How a browser WebSocket to the engine carries its bearer: never in the URL
// (CASA AL1 2.1.1 — a query string lands in logs and history). The token rides
// in the subprotocol list beside `matrx.v1`; the engine echoes only `matrx.v1`
// (app/api/bearer.py). Same pair as @ai-matrx/desktop-protocol's wire.ts
// SUBPROTOCOL / BEARER_PREFIX.

export const ENGINE_WS_SUBPROTOCOL = "matrx.v1";
export const ENGINE_WS_BEARER_PREFIX = "bearer.";

/** Subprotocols for `new WebSocket(url, protocols)`; just `matrx.v1` without a token. */
export function engineWsProtocols(token: string | null | undefined): string[] {
  return token
    ? [ENGINE_WS_SUBPROTOCOL, `${ENGINE_WS_BEARER_PREFIX}${token}`]
    : [ENGINE_WS_SUBPROTOCOL];
}
