"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { readJson, RouteError } from "../lib/request";
import { parseToken } from "../lib/index-wire";
import type { TokenMeta } from "../lib/index-types";
import { useIndex } from "./IndexProvider";

export interface Read<T> {
  readonly data: T | null;
  readonly error: string | null;
  readonly retry: () => void;
}

const SETTLE_MS = 250;

/** Reads a console route, and again whenever indexed data changed or `everyMs` passed. The last good answer stays
 *  on screen during a re-read; an error replaces it, so stale data is never shown as current. */
export function useRead<T>(path: string, parse: (v: unknown) => T, everyMs?: number): Read<T> {
  const { version } = useIndex().feed;
  const [state, setState] = useState<{ path: string; data: T | null; error: string | null }>({
    path,
    data: null,
    error: null,
  });
  const [attempt, setAttempt] = useState(0);
  const parser = useRef(parse);
  const seen = useRef("");

  useEffect(() => {
    const stop = new AbortController();
    const load = async () => {
      try {
        const data = parser.current(await readJson(path, stop.signal));
        if (!stop.signal.aborted) setState({ path, data, error: null });
      } catch (e) {
        if (!stop.signal.aborted)
          setState({ path, data: null, error: e instanceof RouteError ? e.code : "indexer_error" });
      }
    };
    // a burst of events becomes one read; the first read of a path starts at once
    const first = seen.current !== path;
    seen.current = path;
    const timer = setTimeout(() => void load(), first ? 0 : SETTLE_MS);
    const poll = everyMs === undefined ? undefined : setInterval(() => void load(), everyMs);
    return () => {
      stop.abort();
      clearTimeout(timer);
      clearInterval(poll);
    };
  }, [path, version, attempt, everyMs]);

  const retry = useCallback(() => {
    setAttempt((n) => n + 1);
  }, []);
  const current = state.path === path ? state : { data: null, error: null };
  return { data: current.data, error: current.error, retry };
}

const tokens = new Map<string, Promise<TokenMeta | null>>();

/** Token of an address (a token, or a marketplace's payment token). Undefined while loading, null if unknown. */
export function useToken(address: string): TokenMeta | null | undefined {
  const [found, setFound] = useState<{ address: string; meta: TokenMeta | null } | null>(null);
  useEffect(() => {
    let live = true;
    let read = tokens.get(address);
    if (read === undefined) {
      read = readJson(`/api/token/${address}`)
        .then(parseToken)
        .catch((e: unknown) => {
          // "not a token" is an answer; anything else may work later
          if (!(e instanceof RouteError && e.code === "not_a_token")) tokens.delete(address);
          return null;
        });
      tokens.set(address, read);
    }
    void read.then((meta) => {
      if (live) setFound({ address, meta });
    });
    return () => {
      live = false;
    };
  }, [address]);
  return found?.address === address ? found.meta : undefined;
}
