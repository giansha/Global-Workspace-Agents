FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GWA_AGENT_HOME=/data/agent \
    GWA_DAEMON_HOST=0.0.0.0 \
    GWA_DAEMON_PORT=8765

WORKDIR /app

# Create non-root runtime user (UID 1000) and persistent agent data directory
RUN groupadd -g 1000 agent \
    && useradd -m -u 1000 -g 1000 -s /bin/bash agent \
    && mkdir -p /data/agent \
    && chown -R agent:agent /data/agent /app

# Copy package metadata and source, then install gwa
COPY pyproject.toml README.md LICENSE ./
COPY gwa ./gwa
RUN pip install --no-cache-dir . \
    && chown -R agent:agent /app

USER agent

EXPOSE 8765

CMD ["gwa", "daemon"]
