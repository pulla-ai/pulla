FROM node:22-slim AS web
WORKDIR /build
COPY web/package*.json ./
RUN npm ci
COPY web/ .
RUN npm run build && npm run build:mcp-apps

FROM docker:28-cli AS cli
FROM python:3.12-slim
WORKDIR /app
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
RUN pip install --no-cache-dir uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PULLA_RUNTIME=docker
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,id=pulla-uv,target=/root/.cache/uv uv sync --frozen --no-install-project --extra server --extra postgres --extra harness
COPY src/ src/
COPY --from=web /src/pulla/mcp_server/assets/ /app/src/pulla/mcp_server/assets/
RUN --mount=type=cache,id=pulla-uv,target=/root/.cache/uv uv sync --frozen --no-editable --extra server --extra postgres --extra harness
COPY --from=web /build/dist /app/web/dist
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/healthz',timeout=3)"
COPY docker/server-entrypoint.py /app/entrypoint.py
ENTRYPOINT ["python", "/app/entrypoint.py"]
CMD ["--host","0.0.0.0","--port","8780","--data","/data/pulla","--static","/app/web/dist"]
