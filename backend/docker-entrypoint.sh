#!/bin/sh
set -e
case "$1" in
  # Set FORWARDED_ALLOW_IPS to the address of the proxy in front, or every visitor seems to come from the proxy.
  api)     exec uvicorn oryn.api.app:create_app --factory --host 0.0.0.0 --port 8000 --proxy-headers ;;
  worker)  exec python -m oryn.orchestration.worker ;;
  migrate) exec alembic upgrade head ;;
  seed)    shift; exec python -m oryn.seed "$@" ;;
  # Inside the container every address is needed for the port to be reachable; callers still need an API key.
  mcp)     exec python -m oryn.mcp_server --http --host 0.0.0.0 ;;
  *)       exec "$@" ;;
esac
