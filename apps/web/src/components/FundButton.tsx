"use client";
import { useState } from "react";
import { errorMessage } from "../lib/messages";
import { postJson, RouteError } from "../lib/request";
import { Button } from "./Button";

/** Test money on the local chain. */
export function FundButton({
  account,
  label,
  onFunded,
}: {
  account: string;
  label: string;
  onFunded?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [funded, setFunded] = useState(false);
  async function fund() {
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/demo/fund", { account });
      setFunded(true);
      onFunded?.();
    } catch (e) {
      setError(e instanceof RouteError ? e.code : "generic");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <Button
        loading={busy}
        disabled={funded}
        onClick={() => void fund()}
        data-testid="fund"
        data-funded={funded}
      >
        {label}
      </Button>
      {error !== null && (
        <p role="alert" className="mt-2 text-sm text-block">
          {errorMessage(error)}
        </p>
      )}
    </div>
  );
}
