"use client";
import { useState } from "react";
import { messages } from "../lib/messages";

export function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="rounded-xs px-1.5 py-0.5 text-xs text-text-secondary hover:bg-bg-surface-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
      aria-label={`${messages.owner.copy} ${label}`}
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => {
            setCopied(false);
          }, 1500);
        });
      }}
    >
      {copied ? messages.owner.copied : messages.owner.copy}
    </button>
  );
}
