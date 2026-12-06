/**
 * A session token never rides in an engine URL (CASA AL1 2.1.1): the engine
 * refuses `?token=`. SSE streams go through the generated operations with an
 * Authorization header; WebSockets carry the token in the subprotocol list
 * beside `matrx.v1`. These pin every moved caller.
 */

import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { __resetSignedOutFence, engine, streamMediaRuntimeStatus } from "./api";
import { followEngineSse, engineApiAt } from "./engine-client";
import { engineWsProtocols } from "./engine-ws-auth";
import { streamSystemLog } from "@ai-matrx/api/computer";

const api = engine as any;

const sse = (...frames: string[]) =>
  new Response(frames.map((f) => `${f}\n\n`).join(""), {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  });

function authOf(init: RequestInit | undefined): string | null {
  const h = init?.headers;
  if (!h) return null;
  if (h instanceof Headers) return h.get("authorization");
  const rec = h as Record<string, string>;
  return rec.Authorization ?? rec.authorization ?? null;
}


beforeEach(() => {
  __resetSignedOutFence();
  api.baseUrl = "http://engine.test";
  api.wsUrl = "ws://engine.test/ws";
  api._getAccessToken = async () => "secret-token";
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

it("capability install stream: header bearer, no token in the URL", async () => {
  vi.mocked(fetch).mockResolvedValue(sse('data: {"status":"complete","capability_id":"w"}'));
  const events: unknown[] = [];
  engine.streamCapabilityInstall("w", (e) => events.push(e));
  await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled(), { timeout: 10_000 });
  const [url, init] = vi.mocked(fetch).mock.calls[0]!;
  expect(String(url)).toContain("/capabilities/install/stream?capability_id=w");
  expect(String(url)).not.toContain("token");
  expect(authOf(init as RequestInit)).toBe("Bearer secret-token");
  await vi.waitFor(() => expect(events).toEqual([{ status: "complete", capability_id: "w" }]), { timeout: 10_000 });
});

it("capability install stream: a dropped stream reports the lost connection", async () => {
  vi.mocked(fetch).mockResolvedValue(sse('data: {"status":"installing","capability_id":"w"}'));
  const events: any[] = [];
  engine.streamCapabilityInstall("w", (e) => events.push(e));
  await vi.waitFor(() => expect(events.at(-1)?.status).toBe("error"), { timeout: 10_000 });
});

it("media runtime stream: header bearer, no token in the URL", async () => {
  vi.mocked(fetch).mockResolvedValue(sse('data: {"state":"ready"}'));
  const events: unknown[] = [];
  const close = streamMediaRuntimeStatus(
    "http://engine.test",
    async () => "secret-token",
    (s) => events.push(s),
    () => {},
  );
  await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled(), { timeout: 10_000 });
  const [url, init] = vi.mocked(fetch).mock.calls[0]!;
  expect(String(url)).toContain("/image-gen/runtime/stream");
  expect(String(url)).not.toContain("token");
  expect(authOf(init as RequestInit)).toBe("Bearer secret-token");
  await vi.waitFor(() => expect(events).toEqual([{ state: "ready" }]), { timeout: 10_000 });
  close();
});

it("log streams (the generated op the Activity log uses): header bearer, unnamed frames only", async () => {
  vi.mocked(fetch).mockResolvedValue(sse("data: line one", "event: other\ndata: skipped"));
  const lines: string[] = [];
  let dropped = false;
  followEngineSse(
    (signal) => streamSystemLog(engineApiAt("http://engine.test", "secret-token"), undefined, { signal, totalTimeoutMs: null }),
    { onMessage: (d) => lines.push(d), onDrop: () => (dropped = true) },
  );
  await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled(), { timeout: 10_000 });
  const [url, init] = vi.mocked(fetch).mock.calls[0]!;
  expect(String(url)).toBe("http://engine.test/logs/stream");
  expect(authOf(init as RequestInit)).toBe("Bearer secret-token");
  await vi.waitFor(() => expect(dropped).toBe(true), { timeout: 10_000 });
  expect(lines).toEqual(["line one"]);
});

it("engine and bridge-events WebSockets: token in the subprotocol list, never the URL", async () => {
  const opened: Array<{ url: string; protocols: unknown }> = [];
  class FakeWs {
    static OPEN = 1;
    static CONNECTING = 0;
    readyState = 0;
    onopen: (() => void) | null = null;
    onmessage = null;
    onclose = null;
    onerror = null;
    constructor(url: string, protocols?: unknown) {
      opened.push({ url, protocols });
    }
    close() {}
  }
  vi.stubGlobal("WebSocket", FakeWs);
  const stop = engine.subscribeBridgeEvents(() => {});
  await vi.waitFor(() => expect(opened.length).toBe(1), { timeout: 10_000 });
  stop();
  expect(opened[0]).toEqual({
    url: "ws://engine.test/extension/bridge-events",
    protocols: ["matrx.v1", "bearer.secret-token"],
  });
  expect(engineWsProtocols(null)).toEqual(["matrx.v1"]);
});
