/**
 * The web server is the public edge and proxies `/api/v1/*` to the API, so it must not pass on a
 * client-supplied `X-Forwarded-For`: the API rate-limits by that address.
 *
 * Set `SNIPOPS_TRUSTED_PROXY_HOPS` to the number of reverse proxies in front of this server
 * (load balancer, CDN); the default 0 means "use the TCP peer address".
 */
import http, { type IncomingMessage, type ServerResponse } from "node:http";

const MAX_API_BODY = 5 * 1024 * 1024;

export function clientAddress(forwarded: string | undefined, peer: string, hops: number): string {
  const chain = (forwarded ?? "").split(",").map((part) => part.trim()).filter(Boolean);
  if (hops <= 0 || chain.length < hops) return peer;
  return chain[chain.length - hops];
}

function sanitize(req: IncomingMessage, hops: number) {
  const header = req.headers["x-forwarded-for"];
  const forwarded = Array.isArray(header) ? header.join(",") : header;
  req.headers["x-forwarded-for"] = clientAddress(forwarded, req.socket.remoteAddress ?? "unknown", hops);
  delete req.headers["x-real-ip"];
  delete req.headers["forwarded"];
}

export function hardenServer() {
  const proto = http.Server.prototype as http.Server & { __snipopsHardened?: boolean };
  if (proto.__snipopsHardened) return;
  proto.__snipopsHardened = true;
  const hops = Number.parseInt(process.env.SNIPOPS_TRUSTED_PROXY_HOPS ?? "0", 10) || 0;
  const emit = proto.emit;
  proto.emit = function (this: http.Server, event: string, ...args: unknown[]) {
    if (event === "request") {
      const [req, res] = args as [IncomingMessage, ServerResponse];
      sanitize(req, hops);
      // Refuse oversized uploads at the door instead of buffering them in the proxy.
      if (req.url?.startsWith("/api/") && Number(req.headers["content-length"] ?? 0) > MAX_API_BODY) {
        res.writeHead(413, { "Content-Type": "application/json", Connection: "close" });
        res.end(JSON.stringify({ detail: { code: "payload_too_large", message: "Request body is too large" } }));
        return true;
      }
    }
    return Reflect.apply(emit, this, [event, ...args]) as boolean;
  } as typeof proto.emit;
}
