export interface Command {
  readonly id: string;
  readonly label: string;
  readonly run: () => void;
}

const SHOWN = 12;

/** Every word of the query must appear in the label; labels with a word that starts like the query come first. */
export function matchCommands(all: readonly Command[], query: string): Command[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const rank = (c: Command) => {
    const label = c.label.toLowerCase();
    if (!words.every((w) => label.includes(w))) return -1;
    return words.filter((w) => label.split(/[\s:/]+/).some((x) => x.startsWith(w))).length;
  };
  return all
    .map((c, i) => ({ c, i, r: rank(c) }))
    .filter((x) => x.r >= 0)
    .sort((a, b) => b.r - a.r || a.i - b.i)
    .slice(0, SHOWN)
    .map((x) => x.c);
}
