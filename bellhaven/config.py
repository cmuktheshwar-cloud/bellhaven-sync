"""Settings. The API token is read from the environment (or a local .env file), never hard-coded."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


_load_dotenv()

BASE_URL = os.environ.get("BH_BASE_URL", "https://analyst-assessment-production.up.railway.app").rstrip("/")
API_URL = f"{BASE_URL}/api/v1"
TOKEN = os.environ.get("BH_TOKEN", "")
DB_PATH = Path(os.environ.get("BH_DB_PATH", ROOT / "state.db"))

# Parent account names as they appear in the CRM. IDs are looked up at runtime.
TARGET_PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Website "care offerings" -> CRM care_type picklist values.
CARE_TYPE_MAP = {
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Memory Support": "Memory Care",
    "Assisted Living": "Assisted Living",
}

CRM_BROWSER_URL = f"{BASE_URL}/crm"  # only used for links in the review app
