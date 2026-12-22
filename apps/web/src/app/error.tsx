"use client";
import { useEffect } from "react";
import { ErrorState } from "../components/states";

/** A bug in a page: said in the console's own words, with the navigation (and the kill switch behind it) still there. */
export default function PageError({ error, reset }: { error: Error; reset: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return <ErrorState code="page_crashed" onRetry={reset} />;
}
