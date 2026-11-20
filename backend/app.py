# backend/app.py
"""
GNDEC College AI Assistant — FastAPI Backend
=============================================
Provides REST endpoints for the GNDEC RAG chatbot.
"""

import asyncio
import logging
import os

# Must be set BEFORE any torch/faiss import so libomp initializes once,
# preventing multiple libomp.dylib copies from conflicting and causing SIGSEGV
# in faiss_index.search() (__kmp_suspend_64 → __kmp_join_barrier crash).
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

from fastapi import FastAPI, Query, HTTPException, Request, UploadFile, File
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from typing import List

from .agent import answer_sync, answer_stream, clear_redis_session
from .chat_store import (
    get_session_history,
    list_sessions,
    register_session,
    get_or_create_session_id,
    close_session_for_phone,
)

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="GNDEC College AI Assistant",
    description="RAG-powered chatbot for Guru Nanak Dev Engineering College, Ludhiana",
    version="1.0.0",
)

# ============================== AUTH MIDDLEWARE ==============================
API_KEY = os.getenv("API_KEY")


@app.middleware("http")
async def verify_api_key(request: Request, call_next):
    # Skip auth for health check and all frontend static routes
    path = request.url.path
    if path == "/health" or not path.startswith("/api"):
        return await call_next(request)

    client_key = request.headers.get("X-API-KEY")
    if client_key != API_KEY:
        return JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized: Invalid or missing API key"},
        )
    return await call_next(request)


# ============================================================================

FRONTEND_URLS = os.getenv("FRONTEND_URLS", "http://localhost:5173,http://localhost:3010").split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_URLS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok", "service": "GNDEC AI Assistant"}


@app.get("/api/start_session")
async def start_session(phone: str = Query(...), session_id: str = Query(...)):
    """Initialise a phone-linked chat session."""
    if not phone or not session_id:
        raise HTTPException(status_code=400, detail="phone and session_id required")

    await register_session(phone.strip(), session_id.strip())
    logging.info(f"Session started: phone={phone}, session_id={session_id}")
    return {"ok": True}


@app.get("/api/ask")
async def ask(
    phone: str = Query(..., max_length=50),
    session_id: str = Query(..., max_length=50),
    q: str = Query(..., max_length=500),
    lang: str = Query("auto", pattern="^(auto|en|hi|pa)$"),
):
    """Synchronous (non-streaming) answer endpoint."""
    if not phone or not session_id:
        raise HTTPException(status_code=400, detail="phone and session_id required")

    logging.info(f"SYNC request: {q!r} (lang: {lang})")
    res = await answer_sync(q, phone, session_id, lang)
    return JSONResponse(res)


async def _with_keepalive(gen, interval: float = 20.0):
    """
    Wrap the answer stream with SSE keepalive comments.

    Yields ": keepalive\\n\\n" whenever no chunk has been produced for `interval`
    seconds. SSE comment lines are ignored by standard EventSource clients, so
    they add no visible output, but they keep bytes flowing so
    nginx/load-balancer read timeouts (typically 30-60s of inactivity) are not
    hit during long LLM generations. The frontend's raw-JSON stream reader may
    log a harmless "Invalid JSON chunk" warning for the comment line; it is
    skipped and does not affect rendering.
    """
    it = gen.__aiter__()
    pending = asyncio.ensure_future(it.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield ": keepalive\n\n"
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                break
            pending = asyncio.ensure_future(it.__anext__())
            yield chunk
    finally:
        if not pending.done():
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
        aclose = getattr(gen, "aclose", None)
        if aclose:
            try:
                await aclose()
            except (asyncio.CancelledError, StopAsyncIteration):
                pass


@app.get("/api/ask_stream")
async def ask_stream_route(
    phone: str = Query(..., max_length=50),
    session_id: str = Query(..., max_length=50),
    q: str = Query(..., max_length=500),
    lang: str = Query("auto", pattern="^(auto|en|hi|pa)$"),
):
    """Streaming answer endpoint — returns JSON chunks via SSE."""
    if not phone or not session_id:
        raise HTTPException(status_code=400, detail="phone and session_id required")

    logging.info(f"STREAM request: {q!r} (lang: {lang})")
    gen = answer_stream(q, phone, session_id, lang)
    return StreamingResponse(
        _with_keepalive(gen),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering for SSE
        },
    )


@app.get("/api/search")
async def search_rag(q: str = Query(...)):
    """Fast FAISS search endpoint that skips LLM generation. Ideal for Voice Agents."""
    from .vectorstore import retriever
    import asyncio
    logging.info(f"SEARCH request: {q!r}")
    docs_raw = await asyncio.to_thread(retriever, q)
    docs_text = "\n\n".join(
        f"Q: {d.metadata.get('question', '')}\nA: {d.metadata.get('answer', '')}" if hasattr(d, 'metadata')
        else f"Q: {d.get('question', '')}\nA: {d.get('answer', '')}"
        for d in docs_raw
    )
    return {"context": docs_text}


ALLOWED_MIMES = ["audio/webm", "audio/mpeg", "audio/mp4", "audio/wav", "audio/x-m4a", "audio/ogg", "audio/flac", "application/octet-stream"]
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB

@app.post("/api/transcribe")
async def transcribe_audio(file: UploadFile = File(...)):
    """Transcribes an uploaded audio file.

    LOCAL-LLM-ONLY MODE (apache-local-llm branch): Groq Whisper is disabled.
    Returns 503 so the frontend can fall back gracefully.
    """
    raise HTTPException(
        status_code=503,
        detail="Audio transcription is disabled in local-LLM mode (Groq Whisper commented out)",
    )
    # if file.content_type not in ALLOWED_MIMES:
    #     raise HTTPException(status_code=400, detail="Invalid file type")
    #
    # content = await file.read()
    # if len(content) > MAX_FILE_SIZE:
    #     raise HTTPException(status_code=400, detail="File too large")
    #
    # import tempfile
    # from groq import Groq
    #
    # groq_api_key = os.getenv("GROQ_API_KEY")
    # if not groq_api_key:
    #     raise HTTPException(status_code=500, detail="GROQ_API_KEY not configured")
    #
    # client = Groq(api_key=groq_api_key)
    #
    # # Save uploaded file to temp file
    # try:
    #     with tempfile.NamedTemporaryFile(delete=False, suffix=".webm") as temp_audio:
    #         temp_audio.write(content)
    #         temp_path = temp_audio.name
    #
    #     with open(temp_path, "rb") as f:
    #         transcription = client.audio.transcriptions.create(
    #             file=(file.filename, f.read()),
    #             model="whisper-large-v3",
    #             response_format="json"
    #         )
    #
    #     os.remove(temp_path)
    #     return {"text": transcription.text}
    # except Exception as e:
    #     logging.exception("Transcription failed")
    #     raise HTTPException(status_code=500, detail=str(e))



@app.get("/api/history")
async def history(
    phone: str = Query(...),
    session_id: str = Query(...),
    limit: int = Query(200),
):
    """Return saved chat messages for a session."""
    rows = await get_session_history(phone, session_id, limit)

    safe_rows = []
    for r in rows:
        r = dict(r)
        if r.get("created_at"):
            r["created_at"] = r["created_at"].isoformat()
        safe_rows.append(r)

    return JSONResponse(safe_rows)


@app.get("/api/sessions")
async def sessions(phone: str = Query(...)):
    """Return list of session IDs for a user."""
    sess = await list_sessions(phone)
    return {"sessions": sess}


@app.get("/api/get_or_create_session")
async def get_or_create_session(phone: str = Query(...)):
    """
    Returns the active session for a phone number,
    or creates a new one if none exists.
    """
    if not phone:
        raise HTTPException(status_code=400, detail="phone is required")

    try:
        sess = await get_or_create_session_id(phone)
        logging.info(f"Session resolved: phone={phone} → {sess}")
        return {"session": sess}
    except Exception:
        logging.exception("Failed to get_or_create_session")
        raise HTTPException(status_code=500, detail="Session service unavailable")


@app.post("/api/close_session")
async def close_session_api(phone: str | None = Query(default=None)):
    """Close all active sessions for a phone number."""
    logging.info(f"[API] close_session | phone={phone!r}")

    if not phone:
        raise HTTPException(status_code=400, detail="Phone is required")

    try:
        session_ids: List[str] = await close_session_for_phone(phone)

        if not session_ids:
            logging.warning("[API] No active sessions found to close")
            return {"closed": False, "mode": "phone", "session_ids": []}

        closed = await clear_redis_session(phone, session_ids)
        logging.info(f"[API] Closed {len(session_ids)} session(s), Redis cleared={closed}")

        return {"closed": closed, "mode": "phone", "session_ids": session_ids}

    except Exception:
        logging.exception("Failed to close session")
        raise HTTPException(status_code=500, detail="Failed to close session")


# ── Serve React frontend (built files) ──────────────────────
import os
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

if os.path.isdir("support_ui/dist"):
    app.mount("/", StaticFiles(directory="support_ui/dist", html=True), name="static")

@app.exception_handler(404)
async def not_found_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api"):
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    if os.path.exists("support_ui/dist/index.html"):
        return FileResponse("support_ui/dist/index.html")
    return JSONResponse(status_code=404, content={"detail": "Not found"})

# and configure Nginx to reverse-proxy all /api/* requests to your FastAPI backend.
