FROM python:3.12-slim

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY scripts ./scripts
RUN uv pip install --system --no-cache .

# Session cookies, addresses and approvals live in the volume, never the image.
ENV LAVKA_MCP_TRANSPORT=streamable-http \
    LAVKA_MCP_PORT=8000 \
    YANDEX_LAVKA_MCP_CONFIG_DIR=/data/config \
    LAVKA_APPROVAL_FILE=/data/approvals.json

RUN useradd --create-home --uid 10001 lavka && install -d -o lavka -g lavka -m 700 /data
USER lavka

EXPOSE 8000
CMD ["lavka-guard"]
