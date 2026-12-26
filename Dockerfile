# One image for the three services in docker-compose.yml: web, worker and adb.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# adb talks to the phones (ADB over Wi-Fi); tzdata so TZ works
RUN apt-get update \
    && apt-get install -y --no-install-recommends adb tzdata \
    && rm -rf /var/lib/apt/lists/*

# Run as a normal user; adb keeps its key in $HOME/.android
RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini main.py worker.py ./
COPY pages ./pages
COPY static ./static
COPY tools ./tools
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
# .android must exist and belong to app, or the adb_keys volume is created as root and adb can't save its key
# config.json (the phone list) is mounted at runtime so edits from the UI survive rebuilds
RUN chmod +x /usr/local/bin/entrypoint.sh \
    && echo '{"devices": []}' > /app/config.json \
    && chown -R app:app /app \
    && install -d -o app -g app -m 700 /home/app/.android

USER app
EXPOSE 8000
ENTRYPOINT ["entrypoint.sh"]
CMD ["web"]
