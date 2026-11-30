# Screenshot module: headless chromium via playwright.
# The base image ships the browsers under /ms-playwright (PLAYWRIGHT_BROWSERS_PATH),
# but not always the python package, so it is installed explicitly and pinned to the
# image's playwright version so the browser build matches.
FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy
WORKDIR /app
RUN pip install --no-cache-dir flask "playwright==1.44.0"
COPY shot.py .
EXPOSE 8080
CMD ["python3", "shot.py"]
