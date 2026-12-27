# The reviewer as ReviewBench runs it. Build from the repository's top directory:
#   docker build --platform linux/amd64 -f eval/reviewbench/Dockerfile -t nonslop-reviewbench .
FROM node:22-trixie-slim AS node
FROM golang:1-trixie AS go
FROM rust:1-slim-trixie AS rust
FROM gradle:8-jdk21 AS gradle

FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates cmake composer curl git libffi-dev libpq-dev libssl-dev libyaml-dev maven \
        openjdk-21-jdk-headless php-cli php-curl php-mbstring php-sqlite3 php-xml php-zip pkg-config procps python3 \
        python3-dev python3-pip python3-venv ripgrep ruby-bundler ruby-dev unzip zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=go /usr/local/go /usr/local/go
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
COPY --from=gradle /opt/gradle /opt/gradle
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo \
    PATH=/usr/local/bin:/usr/local/cargo/bin:/usr/local/go/bin:/opt/gradle/bin:/usr/sbin:/usr/bin:/sbin:/bin
ARG CLAUDE_CODE_VERSION=2.1.358
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g --no-audit --no-fund @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} pnpm@10 yarn@1 \
    && pip3 install --break-system-packages --no-cache-dir uv \
    && git config --system safe.directory '*'
COPY plugin/scripts /opt/nonslop/plugin/scripts
COPY plugin/tools/sandbox /opt/nonslop/plugin/tools/sandbox
COPY plugin/tools/prove /opt/nonslop/plugin/tools/prove
COPY eval/reviewbench/entry.py /opt/nonslop/eval/reviewbench/entry.py
# The container is the outer wall here. Inside it, the project's code runs as another user that cannot read the key. The
# second variable lets the installation of packages use the container's network, which the manifest limits; proofs get none.
ENV NONSLOP_SANDBOX=container NONSLOP_SANDBOX_OPEN_NETWORK=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1
ENTRYPOINT ["python3", "/opt/nonslop/eval/reviewbench/entry.py"]
