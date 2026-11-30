FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy
WORKDIR /app
RUN pip install --no-cache-dir flask
COPY shot.py .
EXPOSE 8080
CMD ["python3", "shot.py"]
