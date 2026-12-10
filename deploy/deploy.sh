#!/usr/bin/env bash
###############################################################################
# deploy.sh — Main deployment script for GNDEC RAG
#
# Usage:
#   ./deploy/deploy.sh [ENV]     # ENV: dev|staging|prod (default: dev)
#
# Steps:
#   1. Validate environment and prerequisites
#   2. Create a timestamped release directory under deploy/releases/
#   3. Build the React frontend (support_ui/dist)
#   4. Rebuild the FAISS vector index (backend/faiss_store/)
#   5. Symlink current -> new release (zero-downtime switch)
#   6. Start/restart the backend on port 8000
#   7. Run health-check.sh; roll back automatically if unhealthy
#   8. Record the release and print a summary
###############################################################################
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT}"

ENV="${1:-dev}"
LOG_FILE="${ROOT}/deploy/logs/deploy-$(date +%Y%m%d-%H%M%S).log"
mkdir -p "${ROOT}/deploy/releases" "${ROOT}/deploy/backups" "${ROOT}/deploy/logs"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log()  { echo -e "${BLUE}[deploy]${NC} $*" | tee -a "${LOG_FILE}"; }
ok()   { echo -e "${GREEN}[ok]${NC} $*"   | tee -a "${LOG_FILE}"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*" | tee -a "${LOG_FILE}"; }
err()  { echo -e "${RED}[err]${NC} $*"   | tee -a "${LOG_FILE}"; }

CURRENT="${ROOT}/current"
BACKEND_PID_FILE="${ROOT}/deploy/.backend.pid"

# ── Cleanup on failure: attempt rollback ─────────────────────────────────────
rollback_on_error() {
  err "Deployment failed — attempting rollback to previous release."
  if "${SCRIPT_DIR}/rollback.sh" "${ENV}" >>"${LOG_FILE}" 2>&1; then
    ok "Automatic rollback succeeded."
  else
    err "Automatic rollback FAILED — manual intervention required."
  fi
  exit 1
}
trap rollback_on_error ERR

# ── 1. Validate environment ─────────────────────────────────────────────────
case "${ENV}" in
  dev|staging|prod) : ;;
  *) err "Invalid environment '${ENV}'. Use dev, staging or prod."; exit 1 ;;
esac

log "Starting deployment for environment '${ENV}' (log: ${LOG_FILE})"

# Load .env if present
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
VENV_PY="${ROOT}/.venv/bin/python"

# ── 2. Prerequisite checks ──────────────────────────────────────────────────
for cmd in curl node npm tar; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    err "Required command not found: ${cmd}"
    exit 1
  fi
done

if [[ ! -x "${VENV_PY}" ]]; then
  err "Python venv not found at ${VENV_PY}. Create it first (python -m venv .venv)."
  exit 1
fi

ok "Prerequisites present."

# ── 3. Create release directory ─────────────────────────────────────────────
RELEASE_NAME="release-$(date +%Y%m%d-%H%M%S)"
RELEASE_DIR="${ROOT}/deploy/releases/${RELEASE_NAME}"
mkdir -p "${RELEASE_DIR}"
ok "Created release directory: ${RELEASE_DIR}"

# Copy the application tree into the release (excluding noisy dirs)
rsync -a --delete \
  --exclude='.venv' --exclude='venv' --exclude='node_modules' --exclude='__pycache__' \
  --exclude='.git' --exclude='deploy' --exclude='*.log' --exclude='*.db' \
  --exclude='faiss_store' --exclude='dist' \
  "${ROOT}/" "${RELEASE_DIR}/" 2>/dev/null || cp -a "${ROOT}/." "${RELEASE_DIR}/"

ok "Application sources staged in release."

# ── 4. Build frontend ───────────────────────────────────────────────────────
log "Building React frontend (support_ui) ..."
if [[ -d "${ROOT}/support_ui" ]]; then
  cd "${ROOT}/support_ui"
  if [[ ! -d node_modules ]]; then
    log "Installing frontend dependencies (npm install) ..."
    npm install --no-audit --no-fund >>"${LOG_FILE}" 2>&1
  fi
  npm run build >>"${LOG_FILE}" 2>&1
  ok "Frontend built."
  cd "${ROOT}"
else
  warn "support_ui/ not found — frontend will not be served."
fi

# ── 5. Rebuild vector index ─────────────────────────────────────────────────
log "Rebuilding FAISS vector index (backend/build_vector_db.py) ..."
"${VENV_PY}" backend/build_vector_db.py >>"${LOG_FILE}" 2>&1
ok "Vector index rebuilt."

# Verify index artifacts exist
if [[ ! -s "${ROOT}/backend/faiss_store/faq.index" ]] || [[ ! -s "${ROOT}/backend/faiss_store/meta.json" ]]; then
  err "FAISS index or meta.json missing after build — aborting deploy."
  exit 1
fi

# ── 6. Zero-downtime symlink switch ─────────────────────────────────────────
# previous -> old current, current -> new release
if [[ -L "${CURRENT}" ]]; then
  OLD_CURRENT="$(readlink "${CURRENT}")"
  ln -sfn "${ROOT}/${OLD_CURRENT}" "${ROOT}/previous" 2>/dev/null || true
  log "Previous release captured: ${OLD_CURRENT}"
fi
ln -sfn "${RELEASE_DIR}" "${CURRENT}"
ok "Symlink current -> ${RELEASE_NAME}"

# ── 7. Start/restart backend ────────────────────────────────────────────────
log "Starting FastAPI backend on ${BACKEND_URL} ..."
# Stop any previously managed backend
if [[ -f "${BACKEND_PID_FILE}" ]]; then
  OLD_PID="$(cat "${BACKEND_PID_FILE}" 2>/dev/null || true)"
  if [[ -n "${OLD_PID}" ]] && kill -0 "${OLD_PID}" 2>/dev/null; then
    kill "${OLD_PID}" 2>/dev/null || true
    sleep 2
    kill -9 "${OLD_PID}" 2>/dev/null || true
  fi
  rm -f "${BACKEND_PID_FILE}"
fi

cd "${ROOT}"
nohup "${VENV_PY}" -m uvicorn backend.app:app \
  --host 0.0.0.0 --port "${BACKEND_PORT}" --env-file .env \
  >>"${ROOT}/deploy/logs/backend-$(date +%Y%m%d-%H%M%S).log" 2>&1 &
echo $! > "${BACKEND_PID_FILE}"
BACKEND_PID="$(cat "${BACKEND_PID_FILE}")"
log "Backend started with PID ${BACKEND_PID}."

# Wait for backend to become ready (up to ~60s)
READY=0
for i in $(seq 1 30); do
  if curl -s --max-time 3 "${BACKEND_URL}/health" 2>/dev/null | grep -q "ok"; then
    READY=1
    break
  fi
  sleep 2
done

if [[ "${READY}" -ne 1 ]]; then
  err "Backend did not become healthy at ${BACKEND_URL}/health."
  rollback_on_error
fi
ok "Backend is healthy."

# ── 8. Run health checks ────────────────────────────────────────────────────
log "Running post-deployment health checks ..."
if ! "${SCRIPT_DIR}/health-check.sh" "${ENV}" >>"${LOG_FILE}" 2>&1; then
  err "Health checks failed — rolling back."
  rollback_on_error
fi
ok "All health checks passed."

# ── 9. Record release ───────────────────────────────────────────────────────
echo "${RELEASE_NAME}" > "${ROOT}/deploy/releases/LATEST"
ok "Deployment complete for environment '${ENV}'."
echo "" | tee -a "${LOG_FILE}"
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "  Environment : ${GREEN}${ENV}${NC}"
echo -e "  Release     : ${GREEN}${RELEASE_NAME}${NC}"
echo -e "  Backend     : ${GREEN}${BACKEND_URL}/health${NC}"
echo -e "  Frontend    : ${GREEN}http://localhost:${FRONTEND_PORT}/${NC}"
echo -e "  API Docs    : ${GREEN}${BACKEND_URL}/docs${NC}"
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo "" | tee -a "${LOG_FILE}"
exit 0