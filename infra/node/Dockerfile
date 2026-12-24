# AgentRail TypeScript services (paymaster sponsor RPC), for hosting (ADR-064). Built from the repo root with the pinned
# pnpm-lock.yaml; only production dependencies reach the final image.
FROM node:26.15.0-alpine AS build
RUN npm install --global --ignore-scripts pnpm@12.29.0
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json ./
COPY packages/sdk packages/sdk
COPY packages/bundler packages/bundler
RUN pnpm install --frozen-lockfile --ignore-scripts --filter @agentrail/bundler... --filter agentrail \
 && pnpm --filter @agentrail/sdk --filter @agentrail/bundler build \
 && pnpm --filter @agentrail/bundler deploy --prod --legacy --ignore-scripts /out

FROM node:26.15.0-alpine
COPY --from=build /out /app
WORKDIR /app
USER node
