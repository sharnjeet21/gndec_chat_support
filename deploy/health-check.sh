#!/usr/bin/env bash
###############################################################################
# health-check.sh — Health check for GNDEC RAG deployment
#
# Usage:
#   ./deploy/health-check.sh [ENV]     # ENV: dev|staging|prod (default: dev)
#
# Exits 0 when all CORE services are healthy. Optional infrastructure
# (frontend, Redis) is reported as warnings and does not cause failure, since
# the cache falls back to in-memory and the frontend may be served separately.
###############################################################################
set -euo pipefail

# ── Resolve repo root (scripts live in deploy/) ──────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT}"

ENV="${1:-dev}"
LOG_FILE="${ROOT}/deploy/logs/health-check-$(date +%Y%m%d-%H%M%S).log"
mkdir -p "${ROOT}/deploy/logs"

# ── Colours ──────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log()  { echo -e "${BLUE}[health]${NC} $*" | tee -a "${LOG_FILE}"; }
ok()   { echo -e "${GREEN}[ok]${NC} $*"   | tee -a "${LOG_FILE}"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*" | tee -a "${LOG_FILE}"; }
err()  { echo -e "${RED}[err]${NC} $*"   | tee -a "${LOG_FILE}"; }

CORE_FAILURES=0
WARN_COUNT=0

# ── Load environment ─────────────────────────────────────────────────────────
ENV_FILE="${ROOT}/.env"
if [[ -f "${ENV_FILE}" ]]; then
  set -a; . "${ENV_FILE}"; set +a
  ok "Loaded environment from ${ENV_FILE}"
else
  warn "${ENV_FILE} not found — using defaults"
fi

BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
BACKEND_URL="http://${BACKEND_HOST}:${BACKEND_PORT}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
FRONTEND_URL="http://localhost:${FRONTEND_PORT}"
API_KEY="${API_KEY:-}"

check() {
  local name="$1"; shift
  if "$@" >>"${LOG_FILE}" 2>&1; then
    ok "${name}"
  else
    err "${name} FAILED"
    CORE_FAILURES=$((CORE_FAILURES + 1))
  fi
}

check_warn() {
  local name="$1"; shift
  if "$@" >>"${LOG_FILE}" 2>&1; then
    ok "${name}"
  else
    warn "${name} not healthy (non-fatal)"
    WARN_COUNT=$((WARN_COUNT + 1))
  fi
}

# ── 1. Backend /health (core) ───────────────────────────────────────────────
check_backend() {
  local code body
  code=$(curl -s -o /tmp/health_body.txt -w "%{http_code}" \
    --max-time 10 --connect-timeout 5 "${BACKEND_URL}/health" 2>/dev/null || echo "000")
  body=$(cat /tmp/health_body.txt 2>/dev/null || true)
  [[ "${code}" == "200" && "${body}" == *"ok"* ]]
}
check "Backend ${BACKEND_URL}/health" check_backend

# ── 2. API /api/ask smoke test (core) — exercises full RAG pipeline ────────
check_api_smoke() {
  if [[ -z "${API_KEY}" ]]; then
    warn "API_KEY not set — skipping /api/ask smoke test"
    return 0
  fi
  local code
  code=$(curl -s -o /tmp/api_smoke.txt -w "%{http_code}" \
    --max-time 20 --connect-timeout 5 \
    -H "X-API-KEY: ${API_KEY}" \
    "${BACKEND_URL}/api/ask?phone=healthcheck&session_id=hc-smoke&q=GNDEC&lang=en" \
    2>/dev/null || echo "000")
  [[ "${code}" == "200" ]]
}
check "API /api/ask smoke test" check_api_smoke

# ── 3. FAISS index + meta (core) ────────────────────────────────────────────
check_faiss() {
  local index="${ROOT}/backend/faiss_store/faq.index"
  local meta="${ROOT}/backend/faiss_store/meta.json"
  [[ -s "${index}" && -s "${meta}" ]]
}
check "FAISS index & meta.json" check_faiss

# ── 4. Frontend (optional) ──────────────────────────────────────────────────
check_frontend() {
  local code
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    --max-time 10 --connect-timeout 5 "${FRONTEND_URL}/" 2>/dev/null || echo "000")
  [[ "${code}" == "200" || "${code}" == "304" ]]
}
check_warn "Frontend ${FRONTEND_URL}/" check_frontend

# ── 5. Redis (optional; cache falls back to in-memory) ──────────────────────
REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
REDIS_PORT="${REDIS_PORT:-6379}"
check_redis() {
  if command -v redis-cli >/dev/null 2>&1; then
    redis-cli -h "${REDIS_HOST}" -p "${REDIS_PORT}" ping >/dev/null 2>&1
  else
    (echo -e "PING\r\n" >/dev/tcp/${REDIS_HOST}/${REDIS_PORT}) >/dev/null 2>&1
  fi
}
check_warn "Redis ${REDIS_HOST}:${REDIS_PORT}" check_redis

# ── Summary ──────────────────────────────────────────────────────────────────
echo "" | tee -a "${LOG_FILE}"
if [[ "${CORE_FAILURES}" -eq 0 ]]; then
  ok "All core health checks passed for environment '${ENV}'."
  if [[ "${WARN_COUNT}" -gt 0 ]]; then
    warn "${WARN_COUNT} optional service(s) not healthy (non-fatal)."
  fi
  exit 0
else
  err "${CORE_FAILURES} core health check(s) failed for environment '${ENV}'."
  exit 1
fi