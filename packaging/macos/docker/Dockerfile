# Build at the repository root with the same allow-listed .dockerignore as the NAS image.
FROM python:3.13-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2 CINEBRIDGE_DATA=/data
WORKDIR /app
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r requirements.lock \
    && mkdir /data && chown 10001:10001 /data && chmod 700 /data
COPY cinebridge ./cinebridge
RUN chmod -R a+rX /app/cinebridge && python -m compileall -q -j 2 cinebridge
USER 10001:10001
VOLUME /data
# This variant shares the Linux VM's network namespace and listens only on its
# loopback. The host forwards loopback to loopback. It never needs a LAN port.
HEALTHCHECK --interval=90s --timeout=4s --start-period=15s --start-interval=2s --retries=2 \
    CMD python -c "from http.client import HTTPConnection as C;c=C('127.0.0.1',8766,timeout=2);c.request('GET','/healthz');assert c.getresponse().status==200"
CMD ["python", "-m", "cinebridge", "serve", "--host", "127.0.0.1", "--port", "8766"]
