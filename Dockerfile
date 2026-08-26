FROM python:3.12-slim

# Keep the image small and predictable.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py tools.py workday_client.py ./

# Run as a non-root user (Cloud Run best practice).
RUN useradd --create-home --shell /usr/sbin/nologin appuser
USER appuser

# Cloud Run injects PORT; default to 8080 for local `docker run`.
ENV PORT=8080
EXPOSE 8080

# No local persistence: the container is fully stateless.
CMD ["python", "server.py"]
