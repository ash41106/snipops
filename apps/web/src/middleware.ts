import { NextResponse, type NextRequest } from "next/server";

const PROTECTED = ["/dashboard", "/findings", "/prs", "/ledger", "/onboarding", "/settings"];
const dev = process.env.NODE_ENV !== "production";

/**
 * Scripts run only with this request's nonce ('strict-dynamic' lets them load their own chunks), so an
 * injected inline script cannot execute. Next reads the nonce from this request header and applies it
 * to its framework scripts; the root layout renders per request so every page gets a fresh one.
 */
export function contentSecurityPolicy(nonce: string): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic' 'wasm-unsafe-eval'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https://img.shields.io",
    "font-src 'self' data:",
    `connect-src 'self' data: blob:${dev ? " ws: wss:" : ""}`,
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  const isProtected = PROTECTED.some((p) => pathname === p || pathname.startsWith(`${p}/`));
  if (isProtected && !req.cookies.get("snipops_session")?.value) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    url.search = "";
    url.searchParams.set("next", `${pathname}${search}`);
    return NextResponse.redirect(url);
  }

  const nonce = btoa(crypto.randomUUID());
  const csp = contentSecurityPolicy(nonce);
  const headers = new Headers(req.headers);
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", csp);
  const res = NextResponse.next({ request: { headers } });
  res.headers.set("Content-Security-Policy", csp);
  return res;
}

export const config = {
  // Every page, but not the API proxy, build assets or files served from /public.
  matcher: [
    {
      source: "/((?!api/|_next/static|_next/image|favicon.ico|brand/|og/|robots.txt|sitemap.xml).*)",
      missing: [{ type: "header", key: "next-router-prefetch" }],
    },
  ],
};
