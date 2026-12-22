"use client";
import { createContext, useContext, useEffect, useMemo, useReducer, useState, type ReactNode } from "react";
import { emptyFeed, parseMessage, reduceFeed, type Feed } from "../lib/feed";
import { list, parseAsOf, parseEvent } from "../lib/index-wire";
import { readJson, RouteError } from "../lib/request";
import { int, obj } from "../lib/wire";

export type Connection = "connecting" | "live" | "offline";

interface IndexState {
  readonly feed: Feed;
  readonly connection: Connection;
  readonly error: string | null;
  readonly chainId: number | null;
}

const Ctx = createContext<IndexState>({
  feed: emptyFeed,
  connection: "connecting",
  error: null,
  chainId: null,
});
const NowCtx = createContext<number>(0);

const RETRY_MIN_MS = 1_000;
const RETRY_MAX_MS = 15_000;

/** One live stream for the whole console: a snapshot first, then every change after its cursor. */
export function IndexProvider({ children }: { children: ReactNode }) {
  const [feed, send] = useReducer(reduceFeed, emptyFeed);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [error, setError] = useState<string | null>(null);
  const [chainId, setChainId] = useState<number | null>(null);

  useEffect(() => {
    let source: EventSource | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = RETRY_MIN_MS;
    const stop = new AbortController();

    const later = (code: string) => {
      source?.close();
      if (stop.signal.aborted) return;
      setConnection("offline");
      setError(code);
      timer = setTimeout(() => void start(), delay);
      delay = Math.min(delay * 2, RETRY_MAX_MS);
    };

    async function start(): Promise<void> {
      let cursor: number;
      try {
        const [status, events] = await Promise.all([
          readJson("/api/index/status", stop.signal),
          readJson("/api/index/events?limit=50", stop.signal),
        ]);
        const o = obj(events, "events");
        cursor = int(o, "cursor");
        setChainId(int(obj(status, "status"), "chainId"));
        send({ kind: "start", events: list(events, "events", parseEvent), tip: parseAsOf(o.asOf) });
      } catch (e) {
        later(e instanceof RouteError ? e.code : "indexer_error");
        return;
      }
      if (stop.signal.aborted) return;
      const es = new EventSource(`/api/stream?after=${cursor}`);
      source = es;
      es.onopen = () => {
        delay = RETRY_MIN_MS;
        setConnection("live");
        setError(null);
      };
      es.onerror = () => {
        // CONNECTING: the browser resumes by itself from the last message; CLOSED: it gave up
        if (es.readyState === EventSource.CLOSED) later("indexer_unreachable");
        else setConnection("connecting");
      };
      for (const kind of ["event", "rollback", "tip"] as const) {
        es.addEventListener(kind, (m: MessageEvent<string>) => {
          try {
            send(parseMessage(kind, m.data));
          } catch {
            later("indexer_error");
          }
        });
      }
    }

    void start();
    return () => {
      stop.abort();
      clearTimeout(timer);
      source?.close();
    };
  }, []);

  const state = useMemo(() => ({ feed, connection, error, chainId }), [feed, connection, error, chainId]);
  return (
    <Ctx value={state}>
      <ChainClock time={feed.tip?.time ?? null}>{children}</ChainClock>
    </Ctx>
  );
}

/** Seconds, in chain time: the last block's timestamp plus the time since it arrived. */
function ChainClock({ time, children }: { time: number | null; children: ReactNode }) {
  const [now, setNow] = useState(0);
  useEffect(() => {
    const arrived = Date.now();
    const base = time ?? Math.floor(arrived / 1000);
    const tick = () => {
      setNow(base + Math.floor((Date.now() - arrived) / 1000));
    };
    tick();
    const timer = setInterval(tick, 1_000);
    return () => {
      clearInterval(timer);
    };
  }, [time]);
  return <NowCtx value={now}>{children}</NowCtx>;
}

export const useIndex = (): IndexState => useContext(Ctx);
export const useChainNow = (): number => useContext(NowCtx);
