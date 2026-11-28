# syntax=docker/dockerfile:1.7
# SnipOps web (Next.js 15, standalone output). Build from the repository root:
#   docker build -f apps/web/Dockerfile -t snipops/web .

ARG NODE_VERSION=22

FROM node:${NODE_VERSION}-alpine AS deps
WORKDIR /app
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM node:${NODE_VERSION}-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
ARG NEXT_PUBLIC_GITHUB_APP_SLUG=""
ENV NEXT_PUBLIC_GITHUB_APP_SLUG=${NEXT_PUBLIC_GITHUB_APP_SLUG}
# Rewrites are resolved at build time in standalone output, so the API origin is a build arg.
ARG SNIPOPS_API_ORIGIN=http://api:8000
ENV SNIPOPS_API_ORIGIN=${SNIPOPS_API_ORIGIN}
COPY --from=deps /app/node_modules ./node_modules
COPY apps/web/ ./
RUN npm run build

FROM node:${NODE_VERSION}-alpine AS runtime
ARG SNIPOPS_API_ORIGIN=http://api:8000
RUN apk add --no-cache tini \
 && addgroup -S -g 10001 snipops && adduser -S -D -H -u 10001 -G snipops snipops
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    SNIPOPS_API_ORIGIN=${SNIPOPS_API_ORIGIN}
COPY --from=build --chown=root:root /app/public ./public
COPY --from=build --chown=root:root /app/.next/standalone ./
COPY --from=build --chown=root:root /app/.next/static ./.next/static
USER 10001:10001
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then(r=>process.exit(r.status<500?0:1)).catch(()=>process.exit(1))"]
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["node", "server.js"]
