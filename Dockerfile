FROM debian:trixie-slim

WORKDIR /app

COPY deploy/apt-packages.txt /tmp/apt-packages.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends $(cat /tmp/apt-packages.txt) \
        python3-pytest python3-httpx mosquitto mosquitto-clients bats shellcheck \
        git openssh-client nodejs curl procps \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /app

ENV PYTHONPATH=/app/src
