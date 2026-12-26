# All your bots in one container: see docker-compose.yml and the README.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core fontconfig && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY puretalk ./puretalk
RUN pip install --no-cache-dir .
COPY store ./store
COPY examples ./examples
ENV PURETALK_STORE=/app PURETALK_BOTS_CONFIG=/config/bots.toml XDG_CONFIG_HOME=/config/state HOME=/tmp PYTHONUNBUFFERED=1
# The store bots' packages (one that has no build for this CPU is tried again when the bot starts).
RUN puretalk bots install
COPY docker-entrypoint.sh /usr/local/bin/
VOLUME /config
ENTRYPOINT ["docker-entrypoint.sh", "puretalk", "bots"]
CMD ["run"]
