FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends mosquitto iproute2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mosquitto.conf /etc/mosquitto/mosquitto.conf
COPY db.py fog.py entrypoint.sh ./
COPY templates ./templates

RUN chmod +x /app/entrypoint.sh && mkdir -p /data

EXPOSE 8000 1883
CMD ["/app/entrypoint.sh"]
