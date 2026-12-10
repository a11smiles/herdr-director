FROM node:24-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends openssh-client git && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/harnesses
COPY harness-package.json package.json
COPY harness-package-lock.json package-lock.json
RUN npm ci --no-audit --no-fund --ignore-scripts && node node_modules/@anthropic-ai/claude-code/install.cjs
ENV PATH="/opt/harnesses/node_modules/.bin:${PATH}"
