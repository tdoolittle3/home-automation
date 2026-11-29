# world-preview — headless Chromium thumbnail renderer (docs/world.md
# "Preview thumbnails"). Zero npm dependencies: render.mjs speaks the
# DevTools protocol over Node's built-in WebSocket, so the only moving part
# is the distro Chromium.
#
# Debian, not alpine: Debian's chromium ships SwiftShader + ANGLE, which is
# what WebGL runs on in a GPU-less container. The bookworm tag pins the
# Chromium major line; Debian security updates move it within that line on
# rebuild (no apt version pin — Debian drops old versions from the archive,
# so an exact pin breaks the build within weeks).
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY render.mjs ./

USER node
ENV PORT=8771 WORLD_URL=http://world:8770 CHROMIUM=/usr/bin/chromium IDLE_MS=60000
EXPOSE 8771
# No wget/curl in the slim image; node's fetch does the job.
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8771/healthz').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"
CMD ["node", "render.mjs"]
