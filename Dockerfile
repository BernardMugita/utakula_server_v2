# The API server. Build:   docker build -t utakula-server .
#                 Run:     docker run --env-file .env -p 8000:8000 \
#                            -v /path/to/firebaseCreds.json:/run/secrets/firebase.json:ro \
#                            -e FIREBASE_CREDENTIALS=/run/secrets/firebase.json utakula-server
#
# Configuration comes from the environment (see .env.example); no secret is
# baked into the image. Migrations are a separate step, run once per release:
#                          docker run --env-file .env utakula-server alembic upgrade head

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, so a code change does not reinstall them. Every pin has a
# manylinux wheel for 3.14 on amd64 and arm64, so no compiler is needed.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

RUN useradd --system --uid 10001 --no-create-home app \
    && chmod +x start.sh
USER app

EXPOSE 8000

# Uses /health, so a container whose database is unreachable reports unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/health', timeout=4)"

CMD ["./start.sh"]
