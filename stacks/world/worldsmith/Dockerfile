# worldsmith -- MCP server that lets the Hermes agent build in the world
# (docs/world.md "Hermes: worldsmith"). Built in place by compose, like the
# rest of this stack.
FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY worldsmith.py meaning.py inspiration.py ./

# uid 1000 = ladybird's admin user, which owns the Hermes reports dir the
# previews are written into (bind mount, see docker-compose.yml).
USER 1000:1000
ENV PORT=8772 PYTHONUNBUFFERED=1
EXPOSE 8772
# The port accepting connections is enough: the MCP endpoint itself wants a
# JSON-RPC POST, and the tools depend on the world server, which has its own
# healthcheck.
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8772), 4)" || exit 1
CMD ["python", "worldsmith.py"]
