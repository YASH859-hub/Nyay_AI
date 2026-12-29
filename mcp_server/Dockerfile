# Internal scoped read-only MCP server image (FIX-02 / D17).
# Runs a single worker as non-root user so only one embedding model copy loads per worker.
FROM python:3.12-slim

WORKDIR /app

RUN groupadd --system mcp && useradd --system --gid mcp --no-create-home mcpuser

COPY mcp_server/requirements.txt /app/mcp_server/requirements.txt
RUN pip install --no-cache-dir -r /app/mcp_server/requirements.txt

COPY --chown=mcpuser:mcp backend/__init__.py /app/backend/__init__.py
COPY --chown=mcpuser:mcp backend/app/__init__.py /app/backend/app/__init__.py
COPY --chown=mcpuser:mcp backend/app/schemas/embedding.py /app/backend/app/schemas/embedding.py
COPY --chown=mcpuser:mcp backend/app/intelligence/retrieval /app/backend/app/intelligence/retrieval
COPY --chown=mcpuser:mcp backend/app/intelligence/incidents /app/backend/app/intelligence/incidents
COPY --chown=mcpuser:mcp backend/app/intelligence/agents/__init__.py /app/backend/app/intelligence/agents/__init__.py
COPY --chown=mcpuser:mcp backend/app/intelligence/agents/retrieval.py /app/backend/app/intelligence/agents/retrieval.py
COPY --chown=mcpuser:mcp backend/app/intelligence/agents/incident.py /app/backend/app/intelligence/agents/incident.py
COPY --chown=mcpuser:mcp mcp_server /app/mcp_server

ENV PYTHONUNBUFFERED=1 \
    UVICORN_WORKERS=1

USER mcpuser

EXPOSE 8010

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=2)"

CMD ["python", "-m", "uvicorn", "mcp_server.server:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
