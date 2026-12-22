"use client";
import { useEffect, useState } from "react";
import { readJson, RouteError } from "../lib/request";
import { storedPasskey } from "../lib/passkey";
import type { SetupResponse } from "../lib/types";

export type OwnAccount =
  | { readonly state: "loading" }
  | { readonly state: "none" }
  | { readonly state: "error"; readonly code: string }
  | { readonly state: "ready"; readonly setup: SetupResponse };

/** The account of the passkey stored in this browser. `none`: no passkey, or its account doesn't exist yet. */
export function useOwnAccount(): OwnAccount {
  const [own, setOwn] = useState<OwnAccount>({ state: "loading" });
  useEffect(() => {
    const stop = new AbortController();
    const k = storedPasskey();
    if (k === null) {
      setOwn({ state: "none" });
      return;
    }
    readJson(`/api/setup?x=${k.x}&y=${k.y}&credential=${k.credentialId}`, stop.signal)
      .then((v) => {
        const setup = v as SetupResponse;
        setOwn(setup.deployed ? { state: "ready", setup } : { state: "none" });
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          setOwn({ state: "error", code: e instanceof RouteError ? e.code : "generic" });
      });
    return () => {
      stop.abort();
    };
  }, []);
  return own;
}
