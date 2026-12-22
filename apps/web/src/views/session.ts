import type { SessionState } from "../lib/index-types";

export const SESSION_KIND = {
  active: "allow",
  suspended: "block",
  scheduled: "pending",
  expired: "info",
  revoked: "block",
} as const satisfies Record<SessionState, string>;
