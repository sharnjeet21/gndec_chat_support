#!/usr/bin/env bash
###############################################################################
# backup.sh — Backup database and configs for GNDEC RAG
#
# Usage:
#   ./deploy/backup.sh [ENV]     # ENV: dev|staging|prod (default: dev)
#
# Backs up:
#   - PostgreSQL database (chat_sessions, chat_history) via pg_dump
#   - SQLite database (data.db)
#   - FAISS vector index (backend/faiss_store/)
#   - Configs (.env, .env.example, init.sql)
#   - Data directory (data/)
#
# Archives are stored in deploy/backups/ with timestamps.
###############################################################################
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT}"

ENV="${1:-dev}"
BACKUP_DIR="${ROOT}/deploy/backups"
LOG_FILE="${ROOT}/deploy/logs/backup-$(date +%Y%m%d-%H%M%S).log"
mkdir -p "${BACKUP_DIR}" "${ROOT}/deploy/logs"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log()  { echo -e "${BLUE}[backup]${NC} $*" | tee -a "${LOG_FILE}"; }
ok()   { echo -e "${GREEN}[ok]${NC} $*"   | tee -a "${LOG_FILE}"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*" | tee -a "${LOG_FILE}"; }
err()  { echo -e "${RED}[err]${NC} $*"   | tee -a "${LOG_FILE}"; }

TS="$(date +%Y%m%d-%H%M%S)"
ARCHIVE_PREFIX="gndec-rag-${ENV}-${TS}"

# ── Load environment ─────────────────────────────────────────────────────────
ENV_FILE="${ROOT}/.env"
if [[ -f "${ENV_FILE}" ]]; then
  set -a; . "${ENV_FILE}"; set +a
  ok "Loaded environment from ${ENV_FILE}"
else
  warn "${ENV_FILE} not found — using defaults"
fi

DATABASE_URL="${DATABASE_URL:-postgresql://support_user:support_pass@localhost:5432/support_ai}"
PG_HOST="localhost"
PG_PORT="${PGPORT:-5432}"
PG_USER="${POSTGRES_USER:-support_user}"
PG_DB="${POSTGRES_DB:-support_ai}"
PG_PASSWORD="${POSTGRES_PASSWORD:-support_pass}"

FAISS_DIR="${ROOT}/backend/faiss_store"
DATA_DIR="${ROOT}/data"
SQLITE_DB="${ROOT}/data.db"

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

log "Backup started for environment '${ENV}' (timestamp ${TS})"
log "Working directory: ${WORK_DIR}"

# ── 1. PostgreSQL database ──────────────────────────────────────────────────
backup_postgres() {
  if ! command -v pg_dump >/dev/null 2>&1; then
    warn "pg_dump not found — skipping PostgreSQL backup"
    return 0
  fi
  export PGPASSWORD="${PG_PASSWORD}"
  local dump_file="${WORK_DIR}/postgres_${PG_DB}.sql"
  if PGPASSWORD="${PG_PASSWORD}" pg_dump -h "${PG_HOST}" -p "${PG_PORT}" \
     -U "${PG_USER}" -d "${PG_DB}" >"${dump_file}" 2>/dev/null; then
    ok "PostgreSQL database '${PG_DB}' dumped to ${dump_file}"
  else
    err "pg_dump failed for database '${PG_DB}'"
    return 1
  fi
  unset PGPASSWORD
}
backup_postgres || true

# ── 2. SQLite database ──────────────────────────────────────────────────────
if [[ -f "${SQLITE_DB}" ]]; then
  cp -a "${SQLITE_DB}" "${WORK_DIR}/data.db"
  ok "SQLite database backed up: data.db"
else
  warn "SQLite database data.db not found — skipping"
fi

# ── 3. FAISS vector index ───────────────────────────────────────────────────
if [[ -d "${FAISS_DIR}" ]]; then
  cp -a "${FAISS_DIR}" "${WORK_DIR}/faiss_store"
  ok "FAISS vector index backed up: faiss_store/"
else
  warn "FAISS directory not found — skipping (run build_vector_db.py after restore)"
fi

# ── 4. Configuration files ──────────────────────────────────────────────────
CONFIG_FILES=(".env" ".env.example" ".env.docker" "init.sql" "requirements.txt" "Dockerfile" "docker-compose.yml")
CONFIG_COUNT=0
mkdir -p "${WORK_DIR}/configs"
for f in "${CONFIG_FILES[@]}"; do
  if [[ -f "${ROOT}/${f}" ]]; then
    cp -a "${ROOT}/${f}" "${WORK_DIR}/configs/"
    CONFIG_COUNT=$((CONFIG_COUNT + 1))
  fi
done
ok "${CONFIG_COUNT} config file(s) backed up under configs/"

# ── 5. Data directory ───────────────────────────────────────────────────────
if [[ -d "${DATA_DIR}" ]]; then
  cp -a "${DATA_DIR}" "${WORK_DIR}/data"
  ok "Data directory backed up: data/"
else
  warn "Data directory not found — skipping"
fi

# ── 6. Create archive ───────────────────────────────────────────────────────
ARCHIVE_PATH="${BACKUP_DIR}/${ARCHIVE_PREFIX}.tar.gz"
tar -czf "${ARCHIVE_PATH}" -C "${WORK_DIR}" .
ok "Archive created: ${ARCHIVE_PATH}"
ls -lh "${ARCHIVE_PATH}" | tee -a "${LOG_FILE}"

# ── 7. Retention: keep last N backups per env ───────────────────────────────
RETENTION="${BACKUP_RETENTION:-10}"
OLD_BACKUPS=""
if command -v ls >/dev/null 2>&1; then
  OLD_BACKUPS="$(ls -1t "${BACKUP_DIR}"/gndec-rag-${ENV}-*.tar.gz 2>/dev/null | tail -n +$((RETENTION + 1)) || true)"
fi
if [[ -n "${OLD_BACKUPS}" ]]; then
  while IFS= read -r old; do
    [[ -z "${old}" ]] && continue
    rm -f "${old}"
    log "Removed old backup: $(basename "${old}")"
  done <<< "${OLD_BACKUPS}"
fi

echo "" | tee -a "${LOG_FILE}"
ok "Backup complete for environment '${ENV}'."
echo "  Archive: ${ARCHIVE_PATH}"
exit 0