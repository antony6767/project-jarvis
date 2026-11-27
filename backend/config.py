import os
from dotenv import load_dotenv

load_dotenv()

class Settings:
    JARVIS_MODE: str = os.getenv("JARVIS_MODE", "development")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

settings = Settings()