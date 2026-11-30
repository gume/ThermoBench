# Runtime agent image: python + flask + static docker CLI and compose plugin,
# so the agent can drive the host's docker via the mounted socket.
FROM python:3.10-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && curl -fsSL https://download.docker.com/linux/static/stable/x86_64/docker-27.3.1.tgz \
      | tar xz -C /usr/local/bin --strip-components=1 docker/docker \
 && mkdir -p /usr/local/lib/docker/cli-plugins \
 && curl -fsSL https://github.com/docker/compose/releases/download/v2.29.7/docker-compose-linux-x86_64 \
      -o /usr/local/lib/docker/cli-plugins/docker-compose \
 && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose \
 && apt-get remove -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir flask

WORKDIR /srv/thermobench
COPY runtime/agent.py /app/agent.py
COPY runtime/admin.html /app/admin.html
EXPOSE 8090
CMD ["python3", "/app/agent.py"]
