FROM python:3.12-slim

ARG SOURCE_COMMIT=unknown
LABEL org.opencontainers.image.revision=${SOURCE_COMMIT}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

RUN sed -i 's/\r$//' /app/runtime/run.sh /app/runtime/start.sh /app/runtime/stop.sh \
    && chmod 0755 /app/runtime/run.sh /app/runtime/start.sh /app/runtime/stop.sh \
    && mkdir -p /var/run /var/log/gmagent

EXPOSE 3030 3040

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3030/healthz', timeout=3)" || exit 1

CMD ["/app/runtime/run.sh"]
