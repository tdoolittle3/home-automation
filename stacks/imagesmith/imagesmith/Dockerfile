# imagesmith -- MCP server giving the Hermes agent generate_image
# (docs/hermes.md "Image generation"). Built in place by compose.
FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY imagesmith.py ./

# uid 1000 = ladybird's admin user, which owns the Hermes reports dir the
# pictures are written into (bind mount, see docker-compose.yml).
USER 1000:1000
ENV PORT=8775 PYTHONUNBUFFERED=1
EXPOSE 8775
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8775), 4)" || exit 1
CMD ["python", "imagesmith.py"]
