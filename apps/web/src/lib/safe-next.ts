/**
 * Resolve a `?next=` value to a path on this site, or the fallback.
 * Parsed with the browser's own URL rules, which treat "\\" as "/" and ignore tabs and newlines,
 * so "/\\host" or "/<tab>/host" cannot slip through as a "relative" path.
 */
export function safeNext(next: string | null, origin: string, fallback = "/dashboard"): string {
  if (!next || !next.startsWith("/")) return fallback;
  try {
    const url = new URL(next, origin);
    if (url.origin !== origin || url.pathname.startsWith("//")) return fallback;
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return fallback;
  }
}
