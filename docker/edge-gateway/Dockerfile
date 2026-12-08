FROM python:3.11-alpine

RUN apk add --no-cache iproute2

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY decision.py publisher.py edge.py ./

CMD ["python", "-u", "edge.py"]
