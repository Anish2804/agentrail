import { createClient } from "redis";

export type Redis = ReturnType<typeof redisClient>;

/**
 * While Redis is away, commands fail at once instead of waiting in a queue (`disableOfflineQueue`). A connection that
 * does not even answer pings is closed after `socketTimeout`, which fails what waits on it.
 */
export const redisClient = (url: string) =>
  createClient({
    url,
    disableOfflineQueue: true,
    pingInterval: 1_000,
    socket: { connectTimeout: 3_000, socketTimeout: 4_000 },
  });
