"use client";
import { useEffect, useRef } from "react";
import { EventList } from "../components/EventList";
import { useIndex } from "../components/IndexProvider";
import { PageHeader } from "../components/layout";
import { EmptyState, ErrorState, Skeleton } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { messages } from "../lib/messages";

const m = messages.overview;

export function OverviewView() {
  const { feed, error } = useIndex();
  const newest = feed.events[0]?.seq ?? 0;
  const opened = useRef<number | null>(null);
  useEffect(() => {
    if (feed.version > 0) opened.current ??= newest;
  }, [feed.version, newest]);
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      {error !== null && (
        <div className="mb-4">
          <ErrorState code={error} />
        </div>
      )}
      {feed.rollback !== null && feed.rollback.events > 0 && (
        <p
          role="status"
          data-testid="rollback"
          className="mb-4 flex flex-wrap items-center gap-2 text-sm text-text-secondary"
        >
          <StatusPill kind="info" label={`${messages.live.block} ${feed.rollback.toBlock}`} />
          {messages.live.rollback}
        </p>
      )}
      {feed.version === 0 ? (
        error === null && <Skeleton rows={6} />
      ) : feed.events.length === 0 ? (
        <EmptyState title={m.empty} hint={m.emptyHint} />
      ) : (
        <EventList label={m.feed} events={feed.events} liveAfter={opened.current ?? newest} />
      )}
    </>
  );
}
