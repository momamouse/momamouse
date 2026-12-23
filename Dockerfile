# Stage 1: Build stage
# hadolint ignore=DL3018,DL3042
FROM python:3.15.2-slim AS builder

# Set default TARGETARCH (overridden automatically by Buildx)
ARG TARGETARCH=amd64

# Set working directory in the container
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    python3-dev \
    libffi-dev \
    libssl-dev \
    libpq-dev \
    cargo \
 && rm -rf /var/lib/apt/lists/*

# Copy only requirements first to leverage Docker cache
COPY requirements.txt .
# Upgrade pip and install dependencies into /install, so the next stage copies them without naming the Python version.
# --ignore-installed: without it pip skips anything already in this stage (packaging comes with wheel) & it never reaches the image
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir wheel && \
    pip install --no-cache-dir --prefix=/install --ignore-installed -r requirements.txt

# Copy application code (only for dependency context if required)
COPY . .

# Remove unnecessary build dependencies and caches
RUN apt-get purge -y build-essential gcc python3-dev libffi-dev libssl-dev libpq-dev cargo && \
    apt-get autoremove -y && \
    rm -rf /root/.cache /var/lib/apt/lists/* /tmp/*

# Stage 2: Production stage
FROM python:3.15.2-slim

WORKDIR /app

# Ignore warning about using ENV for secrets
# hadolint ignore=DL3042
ENV MAM_ID=""

# Install runtime dependencies only
RUN apt-get update && apt-get install -y --no-install-recommends \
    libffi8 \
    libssl3 \
    libpq5 \
    sqlite3 \
    curl \
    ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Create a non-root user and necessary directories
RUN adduser --disabled-password --gecos "" appuser && \
    mkdir -p /app/static /app/templates /config && \
    chown -R appuser:appuser /app /config

# Copy only necessary files from build stage
COPY --from=builder /install /usr/local

# Fail the build if a dependency didn't make it into the image
RUN python -m pip check && \
    python -c "import cherrypy, flask, sqlalchemy, qbittorrentapi, transmission_rpc, deluge_client"

# Copy the application code
COPY --chown=appuser:appuser . .

# # Create entrypoint script
RUN echo '#!/bin/sh' > /entrypoint.sh && \
    # Create the /config folder if it doesn't already exist and give it the correct permissions
    echo 'mkdir -p /config' >> /entrypoint.sh && \
    echo 'mkdir -p /data/import' >> /entrypoint.sh && \
    echo 'chown -R appuser:appuser /config /data' >> /entrypoint.sh && \
    # Start the flask app through CherryPy without root permissions as appuser
    echo 'exec "$@"' >> /entrypoint.sh && \
    chmod +x /entrypoint.sh

# Health check
HEALTHCHECK --interval=30s --timeout=30s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:5000/api/health || exit 1

# Switch to non-root user
USER appuser

# Make port 5000 available to the world outside this container
EXPOSE 5000

# Run the application with CherryPy
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "app.py"]