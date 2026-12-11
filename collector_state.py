import copy
import threading
from datetime import datetime, timezone

_lock = threading.Lock()
_sections: dict[str, dict] = {}


def update_section(name: str, data: dict) -> None:
    """Thread-safely store the latest summary payload for a collector section."""
    with _lock:
        _sections[name] = copy.deepcopy(data)


def get_snapshot() -> dict:
    """Return a deep copy of all collector summaries with a UTC timestamp."""
    with _lock:
        snapshot = copy.deepcopy(_sections)
    snapshot["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return snapshot
