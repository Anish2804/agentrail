import { Button } from "../components/Button";
import { messages } from "../lib/messages";

export const PAGE = 50;
const MAX = 200;

/** Grows a list up to what one indexer answer can hold; says so when there may be more. */
export function ListFooter({
  shown,
  limit,
  onMore,
}: {
  shown: number;
  limit: number;
  onMore: (limit: number) => void;
}) {
  if (shown < limit) return null;
  return (
    <div className="mt-4 text-center text-sm text-text-secondary">
      {limit < MAX ? (
        <Button
          onClick={() => {
            onMore(Math.min(limit * 2, MAX));
          }}
        >
          {messages.common.showMore}
        </Button>
      ) : (
        messages.common.newest
      )}
    </div>
  );
}
