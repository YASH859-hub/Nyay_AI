# Internal scoped read-only MCP server image (D17).
# Runs a single worker process so only one embedding model copy loads per worker.
FROM python:3.12-slim

WORKDIR /app

COPY mcp_server/requirements.txt /app/mcp_server/requirements.txt
RUN pip install --no-cache-dir -r /app/mcp_server/requirements.txt

COPY backend /app/backend
COPY mcp_server /app/mcp_server

ENV PYTHONUNBUFFERED=1 \
    UVICORN_WORKERS=1

EXPOSE 8010

CMD ["python", "-m", "uvicorn", "mcp_server.server:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
