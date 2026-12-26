FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    BILI_LOTTERY_DATA_DIR=/app/data

WORKDIR /app

# 使用 Debian 镜像，可通过 --build-arg APT_MIRROR=... 覆盖
ARG APT_MIRROR=https://mirrors.aliyun.com
RUN sed -i "s|http://deb.debian.org|${APT_MIRROR}|g" \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
# 使用 PyPI 镜像，可通过 --build-arg PIP_INDEX_URL=... 覆盖
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    UV_INDEX_URL=${PIP_INDEX_URL} \
    UV_DEFAULT_INDEX=${PIP_INDEX_URL}
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" uv \
    && uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/requirements.txt \
    && uv pip install --system --no-cache --index-url "${PIP_INDEX_URL}" -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY . .
RUN mkdir -p /app/data && chown 1000:1000 /app/data && chmod 700 /app/data

CMD ["python", "scheduler.py"]
