/**
 * What the browser lets a page of the console do (ADR-059). A script runs only if the server put this response's nonce on
 * it, or if such a script loaded it: markup that gets into a page cannot bring code along, not even from our own
 * address. Pages talk to this server only, so nothing they know can be sent elsewhere.
 */
export function contentSecurityPolicy(nonce: string, dev: boolean): string {
  return [
    "default-src 'none'",
    // React's development build uses eval for its stack traces
    `script-src 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    // `next dev` adds its styles from script, without a nonce
    `style-src 'self' ${dev ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    // the width of a limit bar is a style attribute; it can style that element and nothing else
    "style-src-attr 'unsafe-inline'",
    "connect-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}
