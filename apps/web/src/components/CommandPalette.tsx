"use client";
import { lazy, Suspense, useEffect, useState } from "react";
import { messages } from "../lib/messages";
import { Button } from "./Button";

const m = messages.palette;
/** Loaded on first use: most visits never open it. */
const Palette = lazy(() => import("./Palette").then((x) => ({ default: x.Palette })));

export function CommandPalette() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        // never on top of another dialog: an owner may be about to sign something there
        setOpen((o) => o || document.querySelector("dialog[open]") === null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, []);
  return (
    <>
      <Button
        size="sm"
        className="mr-auto"
        data-testid="palette-open"
        onClick={() => {
          setOpen(true);
        }}
      >
        {m.open}
        <kbd aria-hidden="true" className="hidden font-mono text-xs text-text-tertiary sm:inline">
          Ctrl K
        </kbd>
      </Button>
      {open && (
        <Suspense>
          <Palette
            onClose={() => {
              setOpen(false);
            }}
          />
        </Suspense>
      )}
    </>
  );
}
