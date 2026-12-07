# syntax=docker/dockerfile:1.7

FROM --platform=$BUILDPLATFORM node:24-bookworm-slim AS build

ARG JANT_BUILD_ID=""

ENV PNPM_HOME=/pnpm
ENV PATH=$PNPM_HOME:$PATH
ENV HUSKY=0
ENV JANT_BUILD_ID=$JANT_BUILD_ID

RUN corepack enable

WORKDIR /src

COPY . .

RUN pnpm install --frozen-lockfile
RUN pnpm --filter @jant/core i18n:compile
RUN pnpm --filter @jant/core build

# Lingui and Vite run on the builder's native architecture. Package on the
# target architecture so better-sqlite3 installs the binary the image needs.
FROM node:24-bookworm-slim AS package

ENV PNPM_HOME=/pnpm
ENV PATH=$PNPM_HOME:$PATH

RUN corepack enable

WORKDIR /src

COPY . .
COPY --from=build /src/packages/core/dist packages/core/dist
COPY --from=build /src/packages/core/src packages/core/src

# The workspace build already ran prepare. Production dependencies still
# need their install scripts on the target architecture.
RUN npm --prefix packages/core pkg delete scripts.prepare \
  && pnpm --config.inject-workspace-packages=true --filter @jant/core deploy --prod /app

FROM node:24-bookworm-slim AS runtime

ENV NODE_ENV=production
ENV HOST=0.0.0.0
ENV PORT=3000
ENV DATA_DIR=/var/lib/jant

WORKDIR /app

# The app user owns the app and its data. /usr/local/bin stays root's, so the
# process can't replace the node binary or the jant link.
RUN mkdir -p /app /var/lib/jant \
  && chown node:node /app /var/lib/jant

COPY --from=package --chown=node:node /app /app

# `jant` on the PATH, as docs/cli.md says: `docker exec … jant migrate`.
RUN ln -s /app/bin/jant.js /usr/local/bin/jant

USER node

VOLUME ["/var/lib/jant"]

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:' + (process.env.PORT || '3000') + '/healthz').then((res) => process.exit(res.ok ? 0 : 1)).catch(() => process.exit(1))"

CMD ["node", "bin/jant.js", "start"]
