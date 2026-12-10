#!/usr/bin/env bash
###############################################################################
# rollback.sh — Roll back GNDEC RAG to the previous release
#
# Usage:
#   ./deploy/rollback.sh [ENV]     # ENV: dev|staging|prod (default: dev)
#
# Restores the previously deployed release (symlink-based zero-downtime rollback),
# verifies it with health-check.sh, and logs the operation.
###############################################################################
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT}"

ENV="${1:-dev}"
LOG_FILE="${ROOT}/deploy/logs/rollback-$(date +%Y%m%d-%H%M%S).log"
mkdir -p "${ROOT}/deploy/logs"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log()  { echo -e "${BLUE}[rollback]${NC} $*" | tee -a "${LOG_FILE}"; }
ok()   { echo -e "${GREEN}[ok]${NC} $*"   | tee -a "${LOG_FILE}"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*" | tee -a "${LOG_FILE}"; }
err()  { echo -e "${RED}[err]${NC} $*"   | tee -a "${LOG_FILE}"; }

RELEASES_DIR="${ROOT}/deploy/releases"
CURRENT="${ROOT}/current"
PREVIOUS="${ROOT}/previous"

# ── Load environment ─────────────────────────────────────────────────────────
ENV_FILE="${ROOT}/.env"
if [[ -f "${ENV_FILE}" ]]; then
  set -a; . "${ENV_FILE}"; set +a
fi

BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
BACKEND_PORT="${BACKEND_PORT:-8000}"

# ── Validate releases directory ─────────────────────────────────────────────
if [[ ! -d "${RELEASES_DIR}" ]]; then
  err "Releases directory ${RELEASES_DIR} not found — nothing to roll back to."
  exit 1
fi

# Build sorted list of releases (newest first) using ls -t (works on bash 3.2).
RELEASES=()
if command -v ls >/dev/null 2>&1; then
  while IFS= read -r r; do
    RELEASES+=("${r}")
  done < <(ls -1dt "${RELEASES_DIR}"/*/ 2>/dev/null | xargs -I{} basename {} 2>/dev/null || true)
fi

RELEASE_COUNT=${#RELEASES[@]}
if [[ "${RELEASE_COUNT}" -eq 0 ]]; then
  err "No releases found in ${RELEASES_DIR} — nothing to roll back to."
  exit 1
fi

log "Available releases (newest first):"
for r in "${RELEASES[@]}"; do log "  - ${r}"; done

# ── Determine current release ───────────────────────────────────────────────
CURRENT_RELEASE=""
if [[ -L "${CURRENT}" ]]; then
  CURRENT_RELEASE="$(readlink "${CURRENT}")"
  CURRENT_RELEASE="$(basename "${CURRENT_RELEASE}")"
  log "Current release: ${CURRENT_RELEASE}"
else
  warn "No current symlink (${CURRENT}) found."
fi

# ── Determine previous release ──────────────────────────────────────────────
PREVIOUS_RELEASE=""
if [[ "${RELEASE_COUNT}" -ge 2 ]]; then
  # If current is the newest, previous is the second newest.
  # Otherwise previous is the newest (fall back to the most recent release).
  if [[ -n "${CURRENT_RELEASE}" && "${RELEASES[0]}" == "${CURRENT_RELEASE}" ]]; then
    PREVIOUS_RELEASE="${RELEASES[1]}"
  else
    PREVIOUS_RELEASE="${RELEASES[0]}"
  fi
elif [[ "${RELEASE_COUNT}" -eq 1 ]]; then
  if [[ -n "${CURRENT_RELEASE}" && "${RELEASES[0]}" == "${CURRENT_RELEASE}" ]]; then
    err "Only one release exists and it is already current — nothing to roll back to."
    exit 1
  else
    PREVIOUS_RELEASE="${RELEASES[0]}"
  fi
fi

if [[ -z "${PREVIOUS_RELEASE}" ]]; then
  err "Could not determine a previous release to roll back to."
  exit 1
fi

PREVIOUS_PATH="${RELEASES_DIR}/${PREVIOUS_RELEASE}"
if [[ ! -d "${PREVIOUS_PATH}" ]]; then
  err "Previous release path does not exist: ${PREVIOUS_PATH}"
  exit 1
fi

log "Rolling back to release: ${PREVIOUS_RELEASE}"

# ── Stop the running backend if managed by this deploy tooling ──────────────
if [[ -f "${ROOT}/deploy/.backend.pid" ]]; then
  OLD_PID="$(cat "${ROOT}/deploy/.backend.pid" 2>/dev/null || true)"
  if [[ -n "${OLD_PID}" ]] && kill -0 "${OLD_PID}" 2>/dev/null; then
    log "Stopping backend PID ${OLD_PID}..."
    kill "${OLD_PID}" 2>/dev/null || true
    sleep 2
    kill -9 "${OLD_PID}" 2>/dev/null || true
    rm -f "${ROOT}/deploy/.backend.pid"
  fi
fi

# ── Atomic symlink swap ─────────────────────────────────────────────────────
# previous -> current, current -> previous_release
if [[ -n "${CURRENT_RELEASE}" && -L "${CURRENT}" ]]; then
  ln -sfn "${ROOT}/${CURRENT}" "${PREVIOUS}" 2>/dev/null || true
fi
ln -sfn "${PREVIOUS_PATH}" "${CURRENT}"
ok "Symlink current -> ${PREVIOUS_RELEASE}"

# ── Health check the rolled-back release ────────────────────────────────────
log "Running health check on rolled-back release..."
if "${SCRIPT_DIR}/health-check.sh" "${ENV}" >>"${LOG_FILE}" 2>&1; then
  ok "Rollback to ${PREVIOUS_RELEASE} completed and healthy."
else
  err "Rollback to ${PREVIOUS_RELEASE} completed but health check FAILED."
  exit 1
fi

echo "" | tee -a "${LOG_FILE}"
ok "Rollback complete. Active release: ${PREVIOUS_RELEASE}"
echo "  Backend: http://${BACKEND_HOST}:${BACKEND_PORT}/health"
exit 0