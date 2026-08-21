FROM node:22-alpine AS web-build

WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY web-src ./web-src
RUN mkdir -p web/vendor && npm run build:web

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=web-build /build/web/vendor/ /app/web/vendor/

RUN sed -i 's/\r$//' /app/runtime/run.sh /app/runtime/start.sh /app/runtime/stop.sh \
    && chmod 0755 /app/runtime/run.sh /app/runtime/start.sh /app/runtime/stop.sh \
    && mkdir -p /var/run /var/log/gmagent

EXPOSE 3030 3040

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3030/healthz', timeout=3)" || exit 1

CMD ["/app/runtime/run.sh"]
