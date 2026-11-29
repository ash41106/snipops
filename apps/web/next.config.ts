import type { NextConfig } from "next";

/**
 * API calls from the browser go to `/api/v1/*` on the web origin and are proxied to the
 * FastAPI backend, so the httpOnly session cookie is first-party (no CORS, no token in JS).
 *
 * `NEXT_DIST_DIR` lets several dev/build processes run side by side on one checkout.
 */
const apiOrigin = (process.env.SNIPOPS_API_ORIGIN ?? "http://127.0.0.1:8000").replace(/\/$/, "");

// Content-Security-Policy is set per request (with a nonce) in src/middleware.ts.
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
