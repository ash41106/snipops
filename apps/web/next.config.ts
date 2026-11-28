import type { NextConfig } from "next";

/**
 * API calls from the browser go to `/api/v1/*` on the web origin and are proxied to the
 * FastAPI backend, so the httpOnly session cookie is first-party (no CORS, no token in JS).
 *
 * `NEXT_DIST_DIR` lets several dev/build processes run side by side on one checkout.
 */
const apiOrigin = (process.env.SNIPOPS_API_ORIGIN ?? "http://127.0.0.1:8000").replace(/\/$/, "");

const dev = process.env.NODE_ENV !== "production";

// Next injects inline bootstrap scripts and the pages are static, so scripts cannot use nonces.
// Everything else is limited to this origin (shields.io serves the validation badges in PR bodies).
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'${dev ? " 'unsafe-eval'" : ""}`,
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

const nextConfig: NextConfig = {
  distDir: process.env.NEXT_DIST_DIR || ".next",
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  async rewrites() {
    return [{ source: "/api/v1/:path*", destination: `${apiOrigin}/api/v1/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/((?!api/).*)",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "Strict-Transport-Security", value: "max-age=31536000" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
