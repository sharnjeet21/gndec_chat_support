# GNDEC RAG Chatbot — Apache deployment (GEMINI primary + OLLAMA fallback)
# Branch: apache-local-llm
#
# This branch runs the FastAPI backend behind Apache httpd (mod_wsgi),
# with Google Gemini as the primary LLM and local Ollama as the fallback.
# Cloud providers (NVIDIA, Groq, OmniRoute) and cloud web search (SerpAPI,
# Tavily) are commented out in the code but can be restored via .env.
#
# ─────────────────────────────────────────────────────────────
# 1. Prerequisites
# ─────────────────────────────────────────────────────────────
#   brew install mod_wsgi          # provides mod_wsgi for Homebrew Apache
#   # or: pip install mod_wsgi && build against your python
#   brew install ollama && ollama serve
#   ollama pull llama3.2:3b       # matches OLLAMA_MODELS in .env
#   redis-server                  # session store (or set REDIS_URL)
#
# ─────────────────────────────────────────────────────────────
# 2. Install python deps
# ─────────────────────────────────────────────────────────────
#   python3 -m venv .venv
#   .venv/bin/pip install -r requirements.txt
#
# ─────────────────────────────────────────────────────────────
# 3. .env (GEMINI + OLLAMA)
# ─────────────────────────────────────────────────────────────
#   MODEL_PROVIDER=MULTI
#   PROVIDER_PRIORITY=GEMINI,OLLAMA
#   GEMINI_API_KEY=<your-gemini-key>         # Get from https://aistudio.google.com/apikey
#   GEMINI_API_BASE=https://generativelanguage.googleapis.com/v1beta/openai/
#   GEMINI_MODELS=gemini-3.5-flash-lite,gemini-2.5-flash-lite
#   OLLAMA_BASE_URL=http://localhost:11434
#   OLLAMA_MODELS=llama3.2:3b
#   REDIS_URL=redis://localhost:6379/0
#   API_KEY=<your key>            # X-API-KEY header for /api/*
#
#   # For LOCAL-ONLY mode (no cloud keys needed), use:
#   # MODEL_PROVIDER=OLLAMA
#   # PROVIDER_PRIORITY=OLLAMA
#
# ─────────────────────────────────────────────────────────────
# 4. Apache vhost (add to /private/etc/apache2/extra/httpd-gndec.conf,
#    then Include it from httpd.conf)
# ─────────────────────────────────────────────────────────────
#   LoadModule wsgi_module /opt/homebrew/lib/httpd/modules/mod_wsgi.so
#
#   WSGIDaemonProcess gndec \
#       python-home=/Users/sharnmac/Developer/gndec_rag/.venv \
#       python-path=/Users/sharnmac/Developer/gndec_rag \
#       processes=2 threads=8 display-name=%{GROUP}
#   WSGIProcessGroup gndec
#   WSGIScriptAlias / /Users/sharnmac/Developer/gndec_rag/wsgi.py
#
#   <Directory /Users/sharnmac/Developer/gndec_rag>
#       Require all granted
#   </Directory>
#
# ─────────────────────────────────────────────────────────────
# 5. Start
# ─────────────────────────────────────────────────────────────
#   sudo apachectl -k restart
#   curl http://localhost/health
#   curl -H "X-API-KEY: <key>" "http://localhost/api/ask?phone=t&session_id=t&q=hi"
#
# ─────────────────────────────────────────────────────────────
# Alternative: reverse-proxy Apache → uvicorn (simpler, no mod_wsgi)
# ─────────────────────────────────────────────────────────────
#   # Start the app:
#   .venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8000
#
#   # Apache config:
#   LoadModule proxy_module modules/mod_proxy.so
#   LoadModule proxy_http_module modules/mod_proxy_http.so
#   ProxyPass        /api/ http://127.0.0.1:8000/api/
#   ProxyPassReverse /api/ http://127.0.0.1:8000/api/
#   ProxyPass        / http://127.0.0.1:8000/
#   ProxyPassReverse / http://127.0.0.1:8000/
#
# The React frontend (support_ui/dist) is served by FastAPI itself
# (app.mount("/", StaticFiles(...))), so both setups work unchanged.
