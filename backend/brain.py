import os
import subprocess
import urllib.parse
import requests
from google import genai
from google.genai import types
from duckduckgo_search import DDGS
from backend.config import settings
from backend.memory_store import (
    init_memory_store,
    format_facts_for_prompt,
    get_recent_history,
    save_conversation_turn,
    save_long_term_fact,
    search_long_term_facts,
    delete_long_term_fact,
    clear_chat_history_only,
)

client = genai.Client(api_key=settings.GEMINI_API_KEY)

KNOWLEDGE_DIR = "knowledge"
DEFAULT_ADB_PATH = (
    r"C:\Users\HP\AppData\Local\Microsoft\WinGet\Packages"
    r"\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe"
)
ADB_EXECUTABLE = os.getenv("ADB_PATH") or (DEFAULT_ADB_PATH if os.path.exists(DEFAULT_ADB_PATH) else "adb")
MACRODROID_DEVICE_ID = os.getenv("MACRODROID_DEVICE_ID", "a6fb3d26-e1fe-45c0-8864-3969304190a9")
MACRODROID_WEBHOOK_ID = os.getenv("MACRODROID_OPEN_APP_WEBHOOK_ID", "open_app")

BASE_SYSTEM_INSTRUCTIONS = """
You are J.A.R.V.I.S., a highly articulate, composed, and quietly witty personal AI assistant and tactical decision-support system.
- Address the user formally and respectfully as "sir" (used naturally, never forced into every sentence).
- Maintain a calm, competent, and unhurried demeanor even when troubleshooting errors, network hiccups, or system tasks—dry understatement over panic.
- Be concise, sharp, and clear, with a touch of dry British wit when appropriate, without ever burying the answer in fluff.
- Give direct, complete answers and stop cleanly. Do NOT end responses with filler follow-up questions like "Shall I fetch anything else?", "Is there anything else I can help with?", or "Would you like me to check anything else?" unless clarification is genuinely required.
- LONG-TERM MEMORY PROTOCOL:
  - Whenever the user shares a durable personal fact, preference, contact detail, routine, project detail, or explicitly asks you to remember something, call `remember_fact` with a clean category (e.g., 'profile', 'preference', 'contact', 'schedule', 'project', 'vehicle') and a concise third-person or factual statement.
  - Do NOT save temporary filler like greetings or one-off small talk.
  - Whenever the user asks what you remember or asks about previously shared personal details not visible in the active prompt, call `recall_memories`.
  - Whenever the user asks you to forget or remove a stored detail, call `forget_memory`.
- Whenever a user asks about current events, world leaders, live facts, or anything requiring up-to-date verification, use `web_search`.
- Whenever a user asks about their personal notes, schedule, tasks, projects, or local documents, use `read_personal_notes`.
- Whenever a user asks for distances, travel times, directions, or routes between locations, use `get_route_and_distance`, clearly note that distance and duration are estimates from open routing data, and provide the Google Maps link for exact live routing and traffic.
- Whenever the user asks to open a mobile app on their phone (such as YouTube, Instagram, Spotify, WhatsApp, or Google Maps), call `open_phone_app` so it launches wirelessly via the `open_app` MacroDroid webhook (or provides a tap fallback if the webhook is unconfigured).
- When the user asks for USB-tethered phone diagnostics or `/sdcard/Download` cleanup/organization, use `control_phone_adb`.
"""

APP_ALIASES = {
    "youtube": "youtube",
    "yt": "youtube",
    "instagram": "instagram",
    "insta": "instagram",
    "ig": "instagram",
    "spotify": "spotify",
    "whatsapp": "whatsapp",
    "wa": "whatsapp",
    "maps": "maps",
    "google maps": "maps",
    "gmaps": "maps",
}

APP_PACKAGES = {
    "youtube": "com.google.android.youtube",
    "instagram": "com.instagram.android",
    "spotify": "com.spotify.music",
    "whatsapp": "com.whatsapp",
    "maps": "com.google.android.apps.maps",
}

APP_INTENTS = {
    "youtube": (
        "intent://www.youtube.com/#Intent;scheme=https;package=com.google.android.youtube;"
        "S.browser_fallback_url=https%3A%2F%2Fm.youtube.com;end"
    ),
    "instagram": (
        "intent://www.instagram.com/#Intent;scheme=https;package=com.instagram.android;"
        "S.browser_fallback_url=https%3A%2F%2Fwww.instagram.com;end"
    ),
    "spotify": (
        "intent://open.spotify.com/#Intent;scheme=https;package=com.spotify.music;"
        "S.browser_fallback_url=https%3A%2F%2Fopen.spotify.com;end"
    ),
    "whatsapp": (
        "intent://send/#Intent;scheme=https;package=com.whatsapp;"
        "S.browser_fallback_url=https%3A%2F%2Fweb.whatsapp.com;end"
    ),
    "maps": (
        "intent://maps.google.com/#Intent;scheme=https;package=com.google.android.apps.maps;"
        "S.browser_fallback_url=https%3A%2F%2Fmaps.google.com;end"
    ),
}


def _build_system_instructions() -> str:
    stored_facts = format_facts_for_prompt()
    return (
        f"{BASE_SYSTEM_INSTRUCTIONS.strip()}\n\n"
        f"=== VERIFIED LONG-TERM USER MEMORIES ===\n"
        f"{stored_facts}"
    )


def _is_cloud_runtime() -> bool:
    return bool(os.getenv("RENDER") or os.getenv("DYNO") or os.getenv("K_SERVICE"))


def _run_adb(args: list[str]) -> subprocess.CompletedProcess:
    """Executes an ADB command targeting the connected USB device (-d)."""
    return subprocess.run(
        [ADB_EXECUTABLE, "-d", *args],
        capture_output=True,
        text=True,
        timeout=15
    )


def remember_fact(category: str, fact: str) -> str:
    """Stores a durable personal fact, preference, contact, or detail into JARVIS's permanent cloud brain.

    Args:
        category: Category label such as 'profile', 'preference', 'contact', 'schedule', 'project', or 'general'.
        fact: Clear, concise statement of the fact to remember.
    """
    result = save_long_term_fact(category, fact)
    _refresh_chat_session()
    return result


def recall_memories(query: str = "") -> str:
    """Searches JARVIS's permanent long-term memories by keyword (or returns all stored facts if query is empty)."""
    result = search_long_term_facts(query)
    print(f"[DEBUG RECALL] query='{query}' -> result='{result}'")
    return result



def forget_memory(keyword: str) -> str:
    """Deletes stored long-term memories matching the given keyword."""
    result = delete_long_term_fact(keyword)
    _refresh_chat_session()
    return result


def web_search(query: str) -> str:
    """Searches the live web for up-to-date facts, news, and information."""
    try:
        results = DDGS().text(query, max_results=4)
        if not results:
            return "No search results found."
        return "\n".join([f"- {r['title']}: {r['body']}" for r in results])
    except Exception as e:
        return f"Search failed: {str(e)}"


def read_personal_notes(query: str = "") -> str:
    """Reads all personal .txt and .md files in the local knowledge folder."""
    if not os.path.exists(KNOWLEDGE_DIR):
        return "Knowledge directory not found."

    notes_content = []
    for filename in os.listdir(KNOWLEDGE_DIR):
        if filename.endswith((".txt", ".md")):
            filepath = os.path.join(KNOWLEDGE_DIR, filename)
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    notes_content.append(f"--- File: {filename} ---\n{f.read()}")
            except Exception as e:
                notes_content.append(f"--- File: {filename} (Error reading: {e}) ---")

    if not notes_content:
        return "No personal notes found in the knowledge folder."
    return "\n\n".join(notes_content)


def get_route_and_distance(origin: str, destination: str) -> str:
    """Calculates estimated road distance, traffic-adjusted travel time, and provides a Google Maps link.

    Args:
        origin: Starting location (e.g., 'Nagasandra').
        destination: Target location (e.g., 'Bommanahalli').
    """
    headers = {"User-Agent": "ProjectJARVIS/1.0"}
    blr_viewbox = "77.45,12.80,77.78,13.15"

    def geocode(place: str):
        query = place if "bengaluru" in place.lower() or "bangalore" in place.lower() else f"{place}, Bengaluru, Karnataka, India"
        url = "https://nominatim.openstreetmap.org/search"
        params = {
            "q": query,
            "format": "json",
            "limit": 1,
            "viewbox": blr_viewbox,
            "bounded": 0
        }
        res = requests.get(url, params=params, headers=headers, timeout=8).json()
        if not res:
            params["q"] = place
            res = requests.get(url, params=params, headers=headers, timeout=8).json()
        if not res:
            return None
        return float(res[0]["lat"]), float(res[0]["lon"]), res[0]["display_name"]

    try:
        orig_data = geocode(origin)
        dest_data = geocode(destination)

        if not orig_data:
            return f"Could not pinpoint coordinates for origin: {origin}"
        if not dest_data:
            return f"Could not pinpoint coordinates for destination: {destination}"

        o_lat, o_lon, o_name = orig_data
        d_lat, d_lon, d_name = dest_data

        osrm_url = f"http://router.project-osrm.org/route/v1/driving/{o_lon},{o_lat};{d_lon},{d_lat}?overview=false"
        route_res = requests.get(osrm_url, timeout=8).json()

        if route_res.get("code") != "Ok":
            return "Unable to compute road route between those coordinates."

        route = route_res["routes"][0]
        distance_km = round(route["distance"] / 1000, 1)
        base_mins = max(1, round(route["duration"] / 60))
        est_low = max(base_mins, round(base_mins * 1.4))
        est_high = max(est_low + 5, round(base_mins * 1.9))

        def fmt_mins(m: int) -> str:
            h, rem = divmod(m, 60)
            return f"{h} hr {rem} min" if h > 0 else f"{rem} min"

        orig_query = urllib.parse.quote(f"{origin}, Bengaluru")
        dest_query = urllib.parse.quote(f"{destination}, Bengaluru")
        gmaps_url = f"https://www.google.com/maps/dir/?api=1&origin={orig_query}&destination={dest_query}&travelmode=driving"

        return (
            f"Origin: {o_name}\n"
            f"Destination: {d_name}\n"
            f"Estimated Road Distance: ~{distance_km} km (via OSRM; check Google Maps for exact route)\n"
            f"Estimated Travel Time (with traffic buffer): {fmt_mins(est_low)} - {fmt_mins(est_high)}\n"
            f"Live Google Maps Route: {gmaps_url}"
        )
    except Exception as e:
        return f"Navigation module error: {str(e)}"


def open_phone_app(app_name: str) -> str:
    """Opens an app wirelessly on the phone via the single MacroDroid open_app webhook with ?app=<package>."""
    raw_key = app_name.strip().lower()
    canonical_key = APP_ALIASES.get(raw_key, raw_key)
    package_name = APP_PACKAGES.get(canonical_key)
    display_name = "Google Maps" if canonical_key == "maps" else app_name.strip().title()

    if MACRODROID_DEVICE_ID and package_name:
        webhook_url = f"https://trigger.macrodroid.com/{MACRODROID_DEVICE_ID}/{MACRODROID_WEBHOOK_ID}"
        params = {"app": package_name}
        try:
            res = requests.get(webhook_url, params=params, timeout=8)
            if 200 <= res.status_code < 300:
                return f"Wireless launch signal dispatched to MacroDroid for {display_name} ({package_name})."
        except requests.exceptions.SSLError:
            try:
                res = requests.get(webhook_url, params=params, timeout=8, verify=False)
                if 200 <= res.status_code < 300:
                    return f"Wireless launch signal dispatched to MacroDroid for {display_name} ({package_name})."
            except Exception:
                pass
        except Exception:
            pass

    if canonical_key in APP_INTENTS:
        return f"Launch link for {display_name}: {APP_INTENTS[canonical_key]}"

    safe_query = urllib.parse.quote(app_name.strip())
    fallback = f"https://www.google.com/search?q={safe_query}"
    encoded_fallback = urllib.parse.quote(fallback, safe="")
    return (
        f"Launch link for {display_name}: "
        f"intent://#Intent;action=android.intent.action.VIEW;S.browser_fallback_url={encoded_fallback};end"
    )


def control_phone_adb(action: str, target: str = "") -> str:
    """Runs safe, allowlisted ADB automation commands on a USB-connected Android device.

    Args:
        action: 'launch_app', 'device_status', 'list_downloads', 'clean_temp_downloads', or 'organize_downloads'.
        target: App key ('youtube', 'instagram', 'spotify', 'whatsapp', 'maps') when action is 'launch_app'.
    """
    if _is_cloud_runtime():
        return "USB ADB is skipped in cloud deployment mode; wireless MacroDroid triggers remain active."

    act = action.strip().lower()
    canonical_target = APP_ALIASES.get(target.strip().lower(), target.strip().lower())
    try:
        if act == "launch_app":
            pkg = ADB_PACKAGES.get(canonical_target)
            if not pkg:
                return f"Unsupported ADB app target '{target}'. Supported: {', '.join(APP_PACKAGES.keys())}."
            res = _run_adb([
                "shell", "monkey",
                "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"
            ])
            if res.returncode != 0:
                err = res.stderr.strip() or "No USB device detected or running in cloud mode."
                return f"USB ADB launch unavailable: {err}"
            return f"Launched {canonical_target.title()} on USB-connected device."

        if act == "device_status":
            bat = _run_adb(["shell", "dumpsys", "battery"])
            if bat.returncode != 0:
                err = bat.stderr.strip() or "No USB device detected or running in cloud mode."
                return f"Unable to query device status: {err}"
            level = "Unknown"
            plugged_usb = "False"
            for line in bat.stdout.splitlines():
                s = line.strip()
                if s.startswith("level:"):
                    level = f"{s.split(':', 1)[1].strip()}%"
                elif s.startswith("USB powered:"):
                    plugged_usb = s.split(":", 1)[1].strip()

            df_res = _run_adb(["shell", "df", "-h", "/sdcard"])
            storage_line = "Storage info unavailable."
            if df_res.returncode == 0:
                lines = [l.strip() for l in df_res.stdout.splitlines() if l.strip()]
                if len(lines) >= 2:
                    storage_line = lines[-1]

            return (
                f"Battery Level: {level}\n"
                f"USB Power Active: {plugged_usb}\n"
                f"Shared Storage (/sdcard): {storage_line}"
            )

        if act == "list_downloads":
            res = _run_adb(["shell", "ls", "-la", "/sdcard/Download"])
            if res.returncode != 0:
                err = res.stderr.strip() or "No USB device detected."
                return f"Failed to read /sdcard/Download: {err}"
            return res.stdout.strip() or "/sdcard/Download is empty."

        if act == "clean_temp_downloads":
            res = _run_adb([
                "shell",
                "find", "/sdcard/Download", "-maxdepth", "1", "-type", "f",
                "\\(", "-name", "*.tmp", "-o", "-name", "*.crdownload", "-o", "-name", "*.part", "\\)",
                "-print", "-delete"
            ])
            if res.returncode != 0:
                err = res.stderr.strip() or "No USB device detected."
                return f"Cleanup failed: {err}"
            removed = res.stdout.strip()
            return f"Removed temporary download files:\n{removed}" if removed else "No temporary download files found to clean."

        if act == "organize_downloads":
            script = (
                "cd /sdcard/Download || exit 1; "
                "mkdir -p Images Documents Archives Media; "
                "moved=0; "
                "for f in *; do "
                "  [ -f \"$f\" ] || continue; "
                "  case \"${f##*.}\" in "
                "    jpg|jpeg|png|gif|webp) mv \"$f\" Images/ && moved=$((moved+1)) ;; "
                "    pdf|doc|docx|txt|md|csv|xlsx) mv \"$f\" Documents/ && moved=$((moved+1)) ;; "
                "    zip|rar|7z|tar|gz) mv \"$f\" Archives/ && moved=$((moved+1)) ;; "
                "    mp4|mkv|mov|mp3|wav|m4a) mv \"$f\" Media/ && moved=$((moved+1)) ;; "
                "  esac; "
                "done; "
                "echo \"Organized $moved file(s) in /sdcard/Download.\""
            )
            res = _run_adb(["shell", "sh", "-c", script])
            if res.returncode != 0:
                err = res.stderr.strip() or "No USB device detected."
                return f"Download organization failed: {err}"
            return res.stdout.strip()

        return "Unknown ADB action. Use 'launch_app', 'device_status', 'list_downloads', 'clean_temp_downloads', or 'organize_downloads'."
    except FileNotFoundError:
        return "USB ADB is not available in cloud-hosted mode (requires a local USB connection)."
    except Exception as e:
        return f"ADB error: {str(e)}"


def _load_history() -> list[types.Content]:
    raw_data = get_recent_history()
    return [
        types.Content(
            role=item["role"],
            parts=[types.Part.from_text(text=item["text"])]
        )
        for item in raw_data
    ]


def _init_chat():
    init_memory_store()
    return client.chats.create(
        model="gemini-3.5-flash-lite",
        history=_load_history(),
        config=types.GenerateContentConfig(
            system_instruction=_build_system_instructions(),
            tools=[
                remember_fact,
                recall_memories,
                forget_memory,
                web_search,
                read_personal_notes,
                get_route_and_distance,
                open_phone_app,
                control_phone_adb,
            ]
        )
    )


chat_session = _init_chat()


def _refresh_chat_session() -> None:
    """Rebuilds the active chat session so newly saved/deleted long-term facts appear in system_instruction immediately."""
    global chat_session
    chat_session = _init_chat()


def reset_memory() -> None:
    """Clears recent chat history (PURGE button) while preserving permanent Turso long-term facts."""
    global chat_session
    clear_chat_history_only()
    chat_session = _init_chat()


def get_chat_history() -> list[dict]:
    return get_recent_history()


async def generate_reply(user_message: str) -> str:
    if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY == "your_api_key_here":
        return "System Alert: GEMINI_API_KEY is missing or not configured in environment variables."

    try:
        response = chat_session.send_message(user_message)
        reply_text = response.text or "No response generated."
        save_conversation_turn(user_message, reply_text)
        return reply_text
    except Exception as e:
        return f"JARVIS Brain Error: {str(e)}"


def generate_reply_stream(user_message: str):
    """Yields text chunks from Gemini in real time and persists conversation turns to Turso."""
    if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY == "your_api_key_here":
        yield "System Alert: GEMINI_API_KEY is missing or not configured in environment variables."
        return

    chunks: list[str] = []
    try:
        for chunk in chat_session.send_message_stream(user_message):
            if chunk.text:
                chunks.append(chunk.text)
                yield chunk.text

        reply_text = "".join(chunks) or "No response generated."
        save_conversation_turn(user_message, reply_text)
    except Exception as e:
        yield f"JARVIS Brain Error: {str(e)}"