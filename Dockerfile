# Image multi-arch (arm64 pour Raspberry Pi 4/5, amd64 pour un VPS)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    JOBRADAR_CONFIG_DIR=/app/config \
    JOBRADAR_DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY jobradar ./jobradar
COPY config ./config

RUN useradd --create-home radar && mkdir -p /data && chown radar /data
USER radar
VOLUME ["/data"]

CMD ["python", "-m", "jobradar", "serve"]
