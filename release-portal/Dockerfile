FROM python:3.12-slim

ARG RELEASE_VERSION=0.0.0-dev
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELEASE_DATA_DIR=/data \
    RELEASE_ARTIFACT_DIR=/artifacts \
    RELEASE_VERSION=${RELEASE_VERSION}

WORKDIR /srv/release-portal

RUN pip install --no-cache-dir "flask>=3.0,<4" "gunicorn>=21,<24"

COPY app ./app
COPY VERSION ./VERSION
COPY wsgi.py ./

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin portal \
    && mkdir -p /data /artifacts \
    && chown -R portal:portal /data /artifacts /srv/release-portal
USER portal

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"

# One process, many threads: release bookkeeping is protected by in-process
# locks plus flock().  A generous timeout lets slow, large-layer pulls run to
# completion in their own threads while publishes keep being served.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "16", "--timeout", "600", "--graceful-timeout", "30", "--access-logfile", "-", "wsgi:app"]
