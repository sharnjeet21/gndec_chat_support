# ---------------------------------------------------------------
# Dockerfile — GNDEC RAG Chatbot (multi-stage, production)
#
# Stage 1: Build the React frontend (support_ui)
# Stage 2: Python backend runtime with security hardening
#
# Build:  docker build -t gndec-rag:latest .
# Run:    docker run --env-file .env -p 8000:8000 gndec-rag:latest
# ---------------------------------------------------------------

# ================================================================
# Stage 1: Frontend builder
# ================================================================
FROM node:20-slim AS frontend-builder

WORKDIR /app/support_ui

# Install only production dependencies needed for the build
COPY support_ui/package*.json ./
RUN npm ci --omit=dev --no-audit --no-fund

COPY support_ui/ ./
RUN npm run build

# ================================================================
# Stage 2: Backend runtime
# ================================================================
FROM python:3.11-slim AS backend

# Prevent Python from writing .pyc files and buffering stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

# Thread-limits to avoid libomp / OpenBLAS conflicts with faiss (see backend/app.py)
ENV OMP_NUM_THREADS=1
ENV MKL_NUM_THREADS=1
ENV OPENBLAS_NUM_THREADS=1
ENV VECLIB_MAXIMUM_THREADS=1

WORKDIR /app

# ----------------------------------------------------------------
# System dependencies (minimal set)
# ----------------------------------------------------------------
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# ----------------------------------------------------------------
# Python dependencies
# ----------------------------------------------------------------
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt \
    && pip install --no-cache-dir python-multipart groq

# ----------------------------------------------------------------
# Non-root user (security: never run the app as root)
# ----------------------------------------------------------------
RUN groupadd -r -g 1000 appuser && useradd -r -u 1000 -g appuser -d /app -s /sbin/nologin appuser

# ----------------------------------------------------------------
# Application code
# ----------------------------------------------------------------
COPY backend ./backend
COPY data ./data

# Pre-built React static assets served by the FastAPI backend
COPY --from=frontend-builder /app/support_ui/dist ./support_ui/dist

# ----------------------------------------------------------------
# Ownership & permissions
# ----------------------------------------------------------------
RUN chown -R appuser:appuser /app

# Switch to non-root user
USER appuser

# ----------------------------------------------------------------
# Expose backend port
# ----------------------------------------------------------------
EXPOSE 8000

# ----------------------------------------------------------------
# Health check (FastAPI /health endpoint)
# ----------------------------------------------------------------
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -f http://127.0.0.1:8000/health || exit 1

# ----------------------------------------------------------------
# Start FastAPI server (gunicorn-style single worker via uvicorn)
# ----------------------------------------------------------------
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000"]
