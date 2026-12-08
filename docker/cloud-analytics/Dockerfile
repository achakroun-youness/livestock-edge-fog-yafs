FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY analytics.py cloud.py ./
COPY templates ./templates

RUN mkdir -p /results

EXPOSE 5002
CMD ["python", "-u", "cloud.py"]
