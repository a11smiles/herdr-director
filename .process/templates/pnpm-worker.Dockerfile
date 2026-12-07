# Build with a project checkout as the context and its registered harness image as HARNESS_IMAGE.
ARG HARNESS_IMAGE
FROM ${HARNESS_IMAGE}
USER root
RUN apt-get update -qq && apt-get install -y --no-install-recommends python3 python3-yaml && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/process-dependencies
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY patches/ ./patches/
RUN npm install --global --no-audit --no-fund "$(node -p 'require("./package.json").packageManager')" \
    && pnpm fetch --frozen-lockfile --store-dir /opt/process-pnpm-store \
    && rm -rf node_modules \
    && chmod -R a+rX,go-w /opt/process-pnpm-store
USER 65534:65534
