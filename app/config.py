"""All configuration comes from environment variables; see .env.example."""
import os
from pathlib import Path


def _load_dotenv() -> None:
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


DATABASE_URL = env("DATABASE_URL", "sqlite:///local.db")
SHEET_ID = env("SHEET_ID")
SHEET_TAB = env("SHEET_TAB", "Companies")
SHEET_CSV = env("SHEET_CSV")  # local stand-in for the Google Sheet
GOOGLE_SERVICE_ACCOUNT_JSON = env("GOOGLE_SERVICE_ACCOUNT_JSON")

GEMINI_API_KEY = env("GEMINI_API_KEY")
GEMINI_MODELS = env("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite").split(",")
GROQ_API_KEY = env("GROQ_API_KEY")
GROQ_MODELS = env("GROQ_MODELS", "openai/gpt-oss-120b").split(",")

# "inline": this process runs the pipeline. "github": hand it to a GitHub Actions runner.
EXECUTION = env("EXECUTION", "inline")
GITHUB_REPO = env("GITHUB_REPO")
GITHUB_DISPATCH_TOKEN = env("GITHUB_DISPATCH_TOKEN")
GITHUB_TOKEN = env("GITHUB_TOKEN")  # optional: raises the GitHub API limit for the signal

WATCH_SECONDS = int(env("WATCH_SECONDS", "60"))  # 0 turns the in-process scheduler off
REFRESH_DAYS = float(env("REFRESH_DAYS", "14"))
SIGNAL_TTL_HOURS = float(env("SIGNAL_TTL_HOURS", "24"))
MAX_PER_RUN = int(env("MAX_PER_RUN", "25"))
MAX_ATTEMPTS = int(env("MAX_ATTEMPTS", "4"))
