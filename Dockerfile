# Cutsmith web app. Build: docker build -t cutsmith .
# Run:   docker run -p 8000:8000 -e CUTSMITH_PASSWORD=change-me -v cutsmith-data:/data cutsmith
# Full stack (web + workers + Redis): see docker-compose.yml and docs/DEPLOY.md
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY cutsmith ./cutsmith
COPY evals ./evals
COPY examples ./examples

# Projects, presets and logs live on a volume so they survive restarts.
ENV CUTSMITH_HOME=/data \
    CUTSMITH_HOST=0.0.0.0 \
    PORT=8000 \
    PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 1000 cutsmith && mkdir -p /data && chown cutsmith /data
USER cutsmith
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["python", "-m", "cutsmith.web"]
