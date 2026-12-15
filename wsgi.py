# wsgi.py — Apache mod_wsgi entry point for the GNDEC RAG chatbot.
#
# LOCAL-LLM-ONLY MODE (apache-local-llm branch):
#   - Only the local Ollama LLM is used (cloud providers commented out in backend/llm/llm.py)
#   - Served behind Apache httpd via mod_wsgi (no uvicorn needed in production)
#
# Apache config (e.g. /private/etc/apache2/extra/httpd-gndec.conf):
#
#   LoadModule wsgi_module /path/to/mod_wsgi.so
#   WSGIDaemonProcess gndec python-home=/Users/sharnmac/Developer/gndec_rag/.venv \
#       python-path=/Users/sharnmac/Developer/gndec_rag \
#       threads=8 processes=2 display-name=gndec-rag
#   WSGIProcessGroup gndec
#   WSGIScriptAlias / /Users/sharnmac/Developer/gndec_rag/wsgi.py
#
#   <Directory /Users/sharnmac/Developer/gndec_rag>
#       Require all granted
#   </Directory>
#
# Then: apachectl restart   (or: sudo apachectl -k graceful)

import os
import sys

# Ensure the project root is on sys.path so `backend` is importable
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Load .env before importing the app (providers, Redis, API key, etc.)
from dotenv import load_dotenv
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

# MODEL_PROVIDER and PROVIDER_PRIORITY are controlled by .env
# Default in llm.py is PROVIDER_PRIORITY=GROQ,OMNIROUTE,NVIDIA,OLLAMA
# os.environ.setdefault("MODEL_PROVIDER", "MULTI")
# os.environ.setdefault("PROVIDER_PRIORITY", "GROQ,OMNIROUTE,NVIDIA,OLLAMA")

from backend.app import app as application  # noqa: E402  (mod_wsgi expects `application`)
