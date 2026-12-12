ARG HARNESS_IMAGE
FROM ${HARNESS_IMAGE} AS harness
FROM mcr.microsoft.com/dotnet/sdk@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb
ARG TARGETARCH
COPY --from=harness /usr/local/bin/node /usr/local/bin/node
COPY --from=harness /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
COPY --from=harness /opt/harnesses /opt/harnesses
ENV PATH="/opt/harnesses/node_modules/.bin:${PATH}"
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && apt-get update -qq && apt-get install -y --no-install-recommends python3 python3-pip python3-yaml openssh-client curl \
    && rm -rf /var/lib/apt/lists/*
RUN case "$TARGETARCH" in \
        arm64) arch=arm64; digest=f796d57334c34e9361575588ee130f8b0a00388e7e42f3b27f7d50d4aecf85ae ;; \
        amd64) arch=x64; digest=216bae5de2b30c57f893286585c7a348e8af7cd36810949831f569d29f495a3b ;; \
        *) exit 1 ;; esac \
    && curl -fsSL --retry 3 "https://github.com/kucherenko/jscpd/releases/download/v5.4.2/jscpd-linux-$arch-gnu.tar.gz" -o /tmp/jscpd.tar.gz \
    && echo "$digest  /tmp/jscpd.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/jscpd.tar.gz -C /usr/local/bin jscpd && rm /tmp/jscpd.tar.gz
WORKDIR /opt/multipli-dependencies
# The adjacent Dockerfile.dockerignore admits dependency manifests and the pnpm launcher.
COPY . .
RUN python3 -m pip install --no-cache-dir --require-hashes --only-binary=:all: --no-deps \
        --target "$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" \
        -r .process/scripts/requirements-instructions.txt \
    && python3 -IB -c 'import markdown_it, mdurl'
ENV DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 NUGET_PACKAGES=/opt/multipli-nuget \
    PLAYWRIGHT_BROWSERS_PATH=/opt/multipli-browsers
RUN npm install --global --no-audit --no-fund "$(node -p 'require("./package.json").packageManager')" \
    && pnpm install --frozen-lockfile --ignore-scripts --store-dir /opt/multipli-pnpm \
    && web/node_modules/.bin/playwright install --with-deps chromium \
    && mkdir -p /opt/multipli-cache && cp -a /root/.cache/pnpm /opt/multipli-cache/pnpm \
    && chmod -R a+rX /opt/multipli-pnpm /opt/multipli-cache /opt/multipli-browsers \
    && rm -rf /var/lib/apt/lists/*
RUN dotnet restore shared/Shared.sln && dotnet restore api/Api.sln && dotnet restore ddl/tests/Ddl.Tests.csproj \
    && chmod -R a+rX /opt/multipli-nuget && mkdir -p /private /usr/local/share/dotnet \
    && ln -s /tmp /private/tmp && cp /usr/share/dotnet/dotnet /usr/local/share/dotnet/ \
    && for entry in /usr/share/dotnet/*; do if test -d "$entry"; then ln -s "$entry" /usr/local/share/dotnet/; fi; done \
    && test "$(/usr/local/share/dotnet/dotnet --version)" = 10.0.404
COPY --chmod=0755 .process/project/worker-pnpm.sh /opt/workspace-tools/pnpm
RUN mkdir -p /opt/workspace-tools/libexec && ln -s /usr/local/bin/pnpm /opt/workspace-tools/libexec/pnpm
ENV PATH="/opt/workspace-tools:${PATH}" DOTNET_CLI_HOME=/tmp/dotnet-home \
    CIRCLE_NODE_TOTAL=1 RAYON_NUM_THREADS=1 TOKIO_WORKER_THREADS=1 UV_THREADPOOL_SIZE=2
RUN apt-get update -qq && apt-get install -y --no-install-recommends locales rsync \
    && localedef -i en_US -f UTF-8 en_US.UTF-8 \
    && localedef -i en_US -f ISO-8859-1 en_US.ISO8859-1 \
    && test "$(LC_ALL=en_US.UTF-8 locale charmap)" = UTF-8 \
    && test "$(LC_ALL=en_US.ISO8859-1 locale charmap)" = ISO-8859-1 \
    && rm -rf /var/lib/apt/lists/*
# The Functions SDK generates another NuGet project during compilation. Exercise
# each host's package references while building the image so offline restores
# can also resolve the generated project's packages.
RUN set -eu; scratch=$(mktemp -d); \
    echo '<Project><ItemGroup><ProjectReference Remove="@(ProjectReference)" /></ItemGroup></Project>' > "$scratch/Directory.Build.targets"; \
    for manifest in api/src/*/*.csproj; do \
        if grep -Fq '"Microsoft.Azure.Functions.Worker.Sdk"' "$manifest"; then \
            host=$(mktemp -d "$scratch/host.XXXXXXXX"); \
            cp "$manifest" "$host/"; \
            dotnet build -m:1 "$host/$(basename "$manifest")" -p:OutputType=Library; \
        fi; \
    done; \
    rm -rf "$scratch"; chmod -R a+rX "$NUGET_PACKAGES"
USER 65534:65534
