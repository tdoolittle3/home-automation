# World — low-poly 3D world server (docs/world.md).
#
# No build step: the client is plain ES modules + an import map, and the two
# libraries (three, rapier) are served straight out of node_modules, pinned by
# package-lock.json. `npm ci` is the whole build.
FROM node:22-alpine

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

COPY server.mjs world.seed.json ./
COPY public ./public

# The node image's uid 1000 = ladybird's admin user, which owns ./data on the
# host (the stacks role creates it), so world.json stays editable over ssh.
USER node
ENV PORT=8770 WORLD_DIR=/data
EXPOSE 8770
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8770/healthz >/dev/null || exit 1
CMD ["node", "server.mjs"]
