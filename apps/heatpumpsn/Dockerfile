# HeatpumpsN controller pod: emulation of the ESP32 firmware, speaking the same MQTT
# contract as the real device.
FROM python:3.11-slim

RUN pip install --no-cache-dir paho-mqtt==2.1.0

WORKDIR /app
COPY controller.py /app/controller.py

ENV PYTHONUNBUFFERED=1
ENV MQTT_HOST=mosquitto \
    MQTT_PORT=1883 \
    HPN_BASE_TOPIC=heatpumpsn/controller \
    HPN_HA_STUB=1

CMD ["python3", "/app/controller.py"]
