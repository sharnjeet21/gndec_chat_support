# wsgi.py — Apache mod_wsgi entry point for the GNDEC RAG chatbot.
#
# Served behind Apache httpd via mod_wsgi (no uvicorn needed in production).
# Provider routing (MODEL_PROVIDER / PROVIDER_PRIORITY) is driven by the .env
# file loaded below; the LLM chain in backend/llm/llm.py reads those vars.
#
# Apache config (e.g. /private/etc/apache2/extra/httpd-gndec.conf).
# Replace <PROJECT_ROOT> below with the absolute path to this repository.
#
#   LoadModule wsgi_module /path/to/mod_wsgi.so
#   WSGIDaemonProcess gndec python-home=<PROJECT_ROOT>/.venv \
#       python-path=<PROJECT_ROOT> \
#       threads=8 processes=2 display-name=gndec-rag
#   WSGIProcessGroup gndec
#   WSGIScriptAlias / <PROJECT_ROOT>/wsgi.py
#
#   <Directory <PROJECT_ROOT>>
#       Require all granted
#   </Directory>
#
# Then: apachectl restart   (or: sudo apachectl -k graceful)

import os
import sys

# Resolve the project root from this file's location so the entry point works
# regardless of the deployment directory (no hardcoded user paths).
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Load .env before importing the app so providers, Redis, API keys, and the
# LLM provider config are available to backend modules. Existing environment
# variables (e.g. set by the Apache daemon) take precedence over .env values.
from dotenv import load_dotenv
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

# Provider selection is controlled by .env (MODEL_PROVIDER / PROVIDER_PRIORITY).
# Provide sensible fallbacks only when .env does not set them, so a missing .env
# does not break the app, while a real .env value always wins. The chain tries
# each provider in PROVIDER_PRIORITY order and falls back to OLLAMA last.
os.environ.setdefault("MODEL_PROVIDER", "MULTI")
os.environ.setdefault("PROVIDER_PRIORITY", "GROQ,OMNIROUTE,NVIDIA,OLLAMA")

from backend.app import app as application  # noqa: E402  (mod_wsgi expects `application`)
