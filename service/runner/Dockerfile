# The container a review runs in. It gets no secret, no mount and no network but the relay.
# Build it from the repository's root: docker build -f service/runner/Dockerfile -t nonslop-runner .
FROM node:22-trixie-slim
# pytest is here because a proof is often a pytest file, and an account can turn package downloads off.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential ca-certificates git procps \
    python3 python3-pip python3-pytest python3-venv ripgrep \
 && rm -rf /var/lib/apt/lists/*
RUN npm install --global @anthropic-ai/claude-code@2.1.358 && npm cache clean --force
COPY plugin /opt/nonslop/plugin
COPY service/runner/entry.py /opt/nonslop/entry.py
ENV DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 PYTHONDONTWRITEBYTECODE=1
# Root here has six capabilities and a read-only system. The engine runs the repository's code as another user.
ENV NONSLOP_SANDBOX=container
WORKDIR /
ENTRYPOINT ["python3", "-I", "/opt/nonslop/entry.py"]
