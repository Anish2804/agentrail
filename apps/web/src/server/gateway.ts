/** The key of the hosted services' gateway (ADR-063). It goes only to that gateway: never to the RPC provider or to
 *  any other address the console calls. */
export function gatewayHeaders(
  url: string,
  env: Readonly<Record<string, string | undefined>> = process.env,
): Record<string, string> {
  const key = env.AGENTRAIL_GATEWAY_KEY ?? "";
  const gateway = env.AGENTRAIL_GATEWAY_URL ?? "";
  if (key === "" || !URL.canParse(gateway) || !URL.canParse(url)) return {};
  return new URL(url).origin === new URL(gateway).origin ? { "x-agentrail-key": key } : {};
}
