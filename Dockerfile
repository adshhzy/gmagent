# syntax=docker/dockerfile:1

ARG UBUNTU_BASE=docker.io/library/ubuntu:22.04
ARG PYTHON_VERSION=3.12.14
ARG PYTHON_SHA256=5c8462af5790baf43a321a1559dbe0db06d1be4300fb85fb53c40060668e548a

FROM ${UBUNTU_BASE} AS python-builder

ARG DEBIAN_FRONTEND=noninteractive
ARG PYTHON_VERSION
ARG PYTHON_SHA256
ARG PYTHON_BUILD_JOBS=2

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libbz2-dev \
        libdb-dev \
        libexpat1-dev \
        libffi-dev \
        libgdbm-dev \
        liblzma-dev \
        libncurses-dev \
        libreadline-dev \
        libsqlite3-dev \
        libssl-dev \
        uuid-dev \
        xz-utils \
        zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/python-build
RUN curl -fsSLO "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tar.xz" \
    && echo "${PYTHON_SHA256}  Python-${PYTHON_VERSION}.tar.xz" | sha256sum -c - \
    && tar -xJf "Python-${PYTHON_VERSION}.tar.xz" --strip-components=1 \
    && ./configure \
        --prefix=/opt/python \
        --enable-shared \
        --with-ensurepip=install \
    && make -j"${PYTHON_BUILD_JOBS}" \
    && make install \
    && rm -rf /tmp/python-build

ENV PATH=/opt/python/bin:$PATH \
    LD_LIBRARY_PATH=/opt/python/lib

WORKDIR /build
COPY requirements.txt pyproject.toml ./
RUN python3.12 -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/python -m pip install --no-cache-dir -r requirements.txt

FROM ${UBUNTU_BASE} AS runtime

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libbz2-1.0 \
        libcrypt1 \
        libdb5.3 \
        libexpat1 \
        libffi8 \
        libgdbm-compat4 \
        libgdbm6 \
        liblzma5 \
        libncursesw6 \
        libreadline8 \
        libsqlite3-0 \
        libssl3 \
        libuuid1 \
        tzdata \
        zlib1g \
    && rm -rf /var/lib/apt/lists/*

COPY --from=python-builder /opt/python /opt/python
COPY --from=python-builder /opt/venv /opt/venv

ENV PATH=/opt/venv/bin:/opt/python/bin:$PATH \
    LD_LIBRARY_PATH=/opt/python/lib \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/ai/gmagent
COPY . ./app

RUN sed -i 's/\r$//' /opt/ai/gmagent/app/scripts/runtime/run.sh /opt/ai/gmagent/app/scripts/runtime/start.sh /opt/ai/gmagent/app/scripts/runtime/stop.sh \
    && chmod 0755 /opt/ai/gmagent/app/scripts/runtime/run.sh /opt/ai/gmagent/app/scripts/runtime/start.sh /opt/ai/gmagent/app/scripts/runtime/stop.sh \
    && mkdir -p /var/run /opt/ai/gmagent/logs /opt/ai/gmagent/conf /opt/ai/gmagent/bin \
    && cp /opt/ai/gmagent/app/scripts/runtime/*.sh /opt/ai/gmagent/bin/

EXPOSE 3030 3040

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3030/healthz', timeout=3)" || exit 1

CMD ["/opt/ai/gmagent/bin/run.sh"]
