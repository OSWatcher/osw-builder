# syntax=docker/dockerfile:1
# forces BuildKit to fetch and use the latest syntax features 1.x.x
#
# Build from the root of the repository: docker build -f osw-builder/Dockerfile .

#
# Build stage
#
FROM python:3.11-slim AS builder

ARG PACKER_VERSION=1.8.6
ARG POETRY_VERSION=1.8.2

SHELL ["/bin/bash", "-o", "pipefail", "-o", "errexit", "-c"]

# Set working directory
WORKDIR /app/osw-builder

# Install build dependencies
RUN apt-get update && apt-get install -y \
    pkg-config libvirt-dev build-essential libguestfs-dev unzip wget && \
    apt-get autoremove && apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Install Poetry
RUN pip install poetry==${POETRY_VERSION}

# Configure Poetry to create virtualenvs in the project directory
RUN poetry config virtualenvs.in-project true

# Copy the path dependencies
COPY neogit ../neogit
COPY oswatcher-plugins ../oswatcher-plugins

# Copy dependency files
COPY osw-builder/pyproject.toml osw-builder/poetry.lock ./

RUN poetry install --only main --no-root

# Copy application code and install
COPY osw-builder .
RUN poetry install --only main

# Download and verify Packer binary
RUN PACKER_SHA256="57d0411e578aea62918d36ed186951139d5d49d44b76e5666d1fbf2427b385ae" && \
    wget https://releases.hashicorp.com/packer/${PACKER_VERSION}/packer_${PACKER_VERSION}_linux_amd64.zip && \
    echo "${PACKER_SHA256} packer_${PACKER_VERSION}_linux_amd64.zip" | sha256sum -c - && \
    unzip packer_${PACKER_VERSION}_linux_amd64.zip && \
    chmod +x packer

#
# Development stage (for CI testing)
#
FROM builder AS dev

# Install development dependencies including test tools
RUN poetry install --with dev

# Install git for CI workflows that might need it
RUN apt-get update && apt-get install -y \
    git && \
    apt-get autoremove && apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Default command runs tests via poetry
CMD ["poetry", "run", "poe", "unit_test"]

#
# Runtime stage
#
FROM python:3.11-slim AS runtime

# Install only runtime dependencies
RUN apt-get update && apt-get install -y \
    libvirt0 libguestfs0 git zstd && \
    apt-get autoremove && apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN groupadd --gid 1000 appuser && \
    useradd --uid 1000 --gid appuser --shell /bin/bash --create-home appuser

# Set working directory
WORKDIR /app/osw-builder

# Copy application code, its path dependencies and the virtual environment
COPY --from=builder /app /app

# Copy Packer binary
COPY --from=builder /app/osw-builder/packer /usr/local/bin/packer

# Change ownership to appuser
RUN chown -R appuser:appuser /app

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PATH="/app/osw-builder/.venv/bin:$PATH"
ENV PACKER_CACHE_DIR="/packer_cache"

# Switch to non-root user
USER appuser

# Command to run the application
ENTRYPOINT ["osw-builder"]
