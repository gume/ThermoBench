# ThermoBench simulator image. All dependencies are installed inside the image;
# nothing is installed on the host.
FROM python:3.10-slim

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
# dev requirements are included so the test suite can run inside the container
# on the remote host (POST /rapi/test)
RUN pip install --no-cache-dir -r requirements.txt -r requirements-dev.txt

COPY thermobench ./thermobench
COPY scenarios ./scenarios
COPY tests ./tests
COPY runtime ./runtime
COPY bin ./bin
COPY docs ./docs
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

EXPOSE 8080
ENTRYPOINT ["docker-entrypoint.sh"]
