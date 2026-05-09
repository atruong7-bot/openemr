# Multi-stage build for the Next.js patient dashboard.
# Stage 1: install deps + build the production bundle.
# Stage 2: minimal runtime that copies only the standalone output.
#
# Next.js 16 / Node 20.9+ minimum (per node_modules/next/dist/docs/01-app/02-guides/upgrading/version-16.md).

FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
# next-auth v5 beta requires --legacy-peer-deps under Next.js 16 + React 19.
RUN npm ci --legacy-peer-deps

FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# Create a non-root user to run the server.
RUN addgroup -S app && adduser -S app -G app

# Copy the built artifacts. Next.js standalone mode would shrink this further
# but requires `output: "standalone"` in next.config.ts; for simplicity we
# ship the full build dir and run `next start`.
COPY --from=builder --chown=app:app /app/.next ./.next
COPY --from=builder --chown=app:app /app/public ./public
COPY --from=builder --chown=app:app /app/node_modules ./node_modules
COPY --from=builder --chown=app:app /app/package.json ./package.json
COPY --from=builder --chown=app:app /app/next.config.ts ./next.config.ts

USER app
EXPOSE 3000
CMD ["npm", "start"]
