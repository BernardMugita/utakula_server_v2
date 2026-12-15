#!/bin/sh
# Starts the API the way production should run it.
#
# One worker, deliberately. The notification scheduler runs inside the app
# process and the rate limiter counts in memory, so a second worker would send
# every reminder twice and double every brute-force allowance. Scale only after
# both move out of the process (a separate scheduler, Redis-backed limits).
#
# Proxy headers are trusted from FORWARDED_ALLOW_IPS only. Behind a reverse
# proxy, name it there, or every caller appears to come from the proxy and
# shares one rate-limit bucket. "*" is safe only where nothing but the proxy
# can reach the container (Cloud Run, Render, a private Docker network).
set -e

exec uvicorn main:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --workers 1 \
    --proxy-headers \
    --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
