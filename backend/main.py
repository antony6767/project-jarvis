import io
import json
import re
from pathlib import Path
import edge_tts
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from backend.brain import generate_reply, generate_reply_stream, reset_memory, get_chat_history

BASE_DIR = Path(__file__).resolve().parent.parent  # C:\project-jarvis
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="JARVIS Core API",
    description="Backend brain for Project JARVIS",
    version="0.4.0"
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Crisp British male neural voice
JARVIS_VOICE = "en-GB-RyanNeural"

class ChatRequest(BaseModel):
    message: str

class SpeakRequest(BaseModel):
    text: str

@app.get("/")
async def serve_dashboard():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")

@app.get("/history")
async def history():
    return {"messages": get_chat_history()}

@app.post("/chat")
async def chat(request: ChatRequest):
    ai_reply = await generate_reply(request.message)
    return {
        "reply": ai_reply,
        "status": "success"
    }

@app.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    def event_generator():
        try:
            for chunk in generate_reply_stream(request.message):
                payload = json.dumps({"chunk": chunk})
                yield f"data: {payload}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            err_payload = json.dumps({"error": str(e)})
            yield f"data: {err_payload}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

@app.post("/speak")
async def speak(request: SpeakRequest):
    # Replace raw URLs with a clean spoken phrase so JARVIS doesn't spell out links
    clean_text = re.sub(r"https?://\S+", "link provided on your screen", request.text)
    # Strip markdown symbols so JARVIS doesn't read asterisks or hashes aloud
    clean_text = re.sub(r"[*#_`>-]", "", clean_text).strip()
    if not clean_text:
        clean_text = "Standing by, sir."

    communicate = edge_tts.Communicate(clean_text, JARVIS_VOICE, rate="+4%")
    audio_stream = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio_stream.write(chunk["data"])
    audio_stream.seek(0)
    return StreamingResponse(audio_stream, media_type="audio/mpeg")

@app.post("/reset")
async def reset_chat():
    reset_memory()
    return {
        "status": "success",
        "message": "Short-term and disk memory wiped."
    }