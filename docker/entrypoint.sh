#!/bin/sh
# Starts one of the services in docker-compose.yml
set -e

case "$1" in
  web)
    # bring the database schema up to date, then serve
    alembic upgrade head
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'
    ;;
  worker)
    exec python worker.py
    ;;
  adb)
    # one shared adb server for web and worker; -a listens on all interfaces inside the compose network
    exec adb -a -P 5037 server nodaemon
    ;;
  *)
    exec "$@"
    ;;
esac
