# syntax=docker/dockerfile:1
# HANNAH, self-hosted: the API server and the web app in one container.
#   docker compose up -d        (see docker-compose.yml and "Docker self-hosting" in README.md)

# ---- the web app (client/dist) ----
FROM node:24-bookworm-slim AS client
WORKDIR /build/client
COPY client/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
# The client imports the model and marketplace catalogs from ../shared.
COPY shared ../shared
COPY client ./
# The site's public address (canonical links, sitemap); empty keeps links relative.
ARG VITE_SITE_URL=""
ENV VITE_SITE_URL=${VITE_SITE_URL} \
    VITE_AVATAR_MODEL_URL=/models/avatar.draco.glb
RUN npm run build

# ---- the server ----
FROM node:24-bookworm-slim AS base

ENV NODE_ENV=production \
    PORT=3001 \
    HOST=0.0.0.0 \
    HANNAH_SERVE_CLIENT=/app/client/dist

# Python runs the built-in robot simulator (robotics/runtime, standard library only).
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install backend Node dependencies first for better layer caching.
COPY server/package*.json ./server/
RUN cd server && npm ci --omit=dev --ignore-scripts --no-audit --no-fund

# The optional Python fallback (backend/) is not part of this image: the
# container runs only the Node server, and backend/requirements.txt includes
# llama-cpp-python, which has no Linux wheel and can't compile here.
COPY server ./server
COPY shared ./shared
# The built-in simulator's runtime, profiles, scenarios and worlds
# (server/robotics/simulator.js looks for them next to the server).
COPY robotics/runtime/hannah_robot ./robotics/runtime/hannah_robot
COPY robotics/profiles ./robotics/profiles
COPY robotics/scenarios ./robotics/scenarios
COPY robotics/worlds ./robotics/worlds
# The web app, served by the server (server/static-client.js).
COPY --from=client /build/client/dist ./client/dist

# Run as the image's unprivileged user; /app/data holds a SQLite database if you use one.
RUN mkdir -p /app/data && chown -R node:node /app/data
USER node

EXPOSE 3001

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:3001/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["npm", "--prefix", "server", "start"]
