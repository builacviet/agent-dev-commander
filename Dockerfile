FROM node:22-bookworm-slim

ARG CODEX_VERSION=0.161.0
ARG DESKTOP_COMMANDER_VERSION=0.3.4

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/node \
    TZ=Asia/Ho_Chi_Minh

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        curl \
        git \
        gh \
        openssh-client \
        python3 \
        python3-pip \
        python3-venv \
        build-essential \
        jq \
        ripgrep \
        procps \
        tzdata \
        openssl \
        python-is-python3 \
    && rm -rf /var/lib/apt/lists/*

# Provision shared development checks at build time, not during Coder tasks.
RUN python3 -m venv /opt/commander-venv \
    && /opt/commander-venv/bin/python -m pip install --no-cache-dir \
        "pytest==9.2.0" \
        "ruff==0.17.0" \
    && /opt/commander-venv/bin/python -m pip check \
    && printf '%s\n' 'export PATH="/opt/commander-venv/bin:$PATH"' \
        > /etc/profile.d/commander-venv.sh

ENV PATH="/opt/commander-venv/bin:${PATH}"

RUN npm install -g \
    @openai/codex@${CODEX_VERSION} \
    @wonderwhy-er/desktop-commander@${DESKTOP_COMMANDER_VERSION}

RUN mkdir -p /workspace /home/node/.codex/skills \
    && touch /workspace/.volume-init \
    && chown -R node:node /workspace /home/node

# Seed an empty named volume with private nonroot ownership.
RUN install -d -m 0700 -o node -g node /home/node/.local/state/commander-dispatch \
    && install -m 0600 -o node -g node /dev/null /home/node/.local/state/commander-dispatch/.volume-init

COPY scripts/commander_monitor.py scripts/codex_dispatch.py /opt/commander-monitor/scripts/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh \
    && chmod 755 /usr/local/bin/entrypoint.sh

USER node

WORKDIR /workspace

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

CMD ["sleep", "infinity"]