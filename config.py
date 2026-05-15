"""
SENTINEL Configuration -- Central configuration module.
All environment variables, constants, and system defaults.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# -- Paths --
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "sentinel.db"

# -- LLM (Groq) --
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
AGENT_MODEL = os.getenv("AGENT_MODEL", "llama-3.3-70b-versatile")

# -- Slack --
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID", "")

# -- GitHub --
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

# -- Sentinel Mode --
SENTINEL_MODE = os.getenv("SENTINEL_MODE", "AUTO")  # AUTO or APPROVAL

# -- Server --
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))

# -- Agent Defaults --
CONFIDENCE_THRESHOLD = 0.7
MAX_RETRY_PER_AGENT = 2
VERIFICATION_POLL_INTERVAL = 5  # seconds
VERIFICATION_MAX_POLLS = 36     # 3 minutes total
RECOVERY_ERROR_RATE_THRESHOLD = 10  # errors/min below this = recovered

# -- Severity Definitions --
SEVERITY_LEVELS = {
    "P1": {"label": "Critical",  "color": "#ef4444", "sla_minutes": 15},
    "P2": {"label": "High",      "color": "#f97316", "sla_minutes": 30},
    "P3": {"label": "Medium",    "color": "#eab308", "sla_minutes": 120},
    "P4": {"label": "Low",       "color": "#22c55e", "sla_minutes": 480},
}
