"use client";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";
import { pageMessages } from "../lib/messages-pages";
import type { AdminResponse } from "../lib/types";
import { Button } from "./Button";
import { authorityOf, OwnerAction } from "./OwnerAction";

/** Pause or unpause. Shows the state the chain reports, never the one just asked for. */
export function KillSwitch({
  admin,
  startOpen = false,
  onConfirmed,
}: {
  admin: AdminResponse;
  startOpen?: boolean;
  onConfirmed: () => void;
}) {
  // what was asked for, kept while the dialog is open even though the account's state changes under it
  const router = useRouter();
  const path = usePathname();
  const [asked, setAsked] = useState<"pause" | "unpause" | null>(startOpen ? next(admin) : null);
  return (
    <>
      <Button
        variant={admin.paused ? "secondary" : "danger"}
        data-testid="kill-switch"
        data-paused={admin.paused}
        onClick={() => {
          setAsked(next(admin));
        }}
      >
        {admin.paused ? pageMessages.change.unpause : pageMessages.change.pause}
      </Button>
      {asked !== null && (
        <OwnerAction
          authority={authorityOf(admin, true)}
          change={{ kind: asked }}
          onClose={() => {
            setAsked(null);
            if (startOpen) router.replace(path); // so that asking for it again opens it again
          }}
          onConfirmed={onConfirmed}
        />
      )}
    </>
  );
}

const next = (a: AdminResponse) => (a.paused ? "unpause" : "pause");
