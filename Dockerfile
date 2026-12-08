FROM node:22-bookworm-slim

ARG CODEX_VERSION=0.174.0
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

# Install PG16 from the official signed PostgreSQL APT repository. Do not
# provision a system cluster: verification owns its disposable nonroot cluster.
RUN install -d -m 0755 /usr/share/postgresql-common/pgdg \
    && curl --fail --silent --show-error --location \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && chmod 0644 /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && printf '%s\n' \
        'Types: deb' \
        'URIs: https://apt.postgresql.org/pub/repos/apt' \
        'Suites: bookworm-pgdg' \
        'Components: main' \
        'Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc' \
        > /etc/apt/sources.list.d/pgdg.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-common \
    && sed -i -E '/^[[:space:]#]*create_main_cluster[[:space:]]*=/d' \
        /etc/postgresql-common/createcluster.conf \
    && printf '\ncreate_main_cluster = false\n' \
        >> /etc/postgresql-common/createcluster.conf \
    && apt-get install -y --no-install-recommends postgresql-16 postgresql-client-16 \
    && clusters="$(pg_lsclusters --no-header)" \
    && test -z "$clusters" \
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

COPY app/commander/ /opt/commander-monitor/commander/
COPY app/scripts/commander_monitor.py app/scripts/codex_dispatch.py app/scripts/one_command_dispatch.py /opt/commander-monitor/scripts/
COPY app/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh \
    && chmod 755 /usr/local/bin/entrypoint.sh

USER node

# Fail the image build if the expected major version or nonroot tools are absent.
RUN test "$(id -u)" != 0 \
    && /usr/lib/postgresql/16/bin/postgres --version | grep -E '^postgres \(PostgreSQL\) 16\.' \
    && test -x /usr/lib/postgresql/16/bin/initdb \
    && test -x /usr/lib/postgresql/16/bin/pg_ctl \
    && test -x /usr/lib/postgresql/16/bin/psql \
    && test -x /usr/lib/postgresql/16/bin/pg_isready

WORKDIR /workspace

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

CMD ["sleep", "infinity"]