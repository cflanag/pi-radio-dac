"""Radio directory lookup and locally saved station favorites."""

import json
import os
import fcntl
from pathlib import Path
import re
import tempfile
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


RADIO_BROWSER_URL = "https://de1.api.radio-browser.info/json/stations/search"
DIRECTORY_TIMEOUT_SECONDS = 8
MAX_SEARCH_RESULTS = 30
MAX_FAVORITES = 100
_favorites_lock = threading.Lock()


def normalize_station(value):
    """Return a compact public station record from a Radio Browser record."""
    if not isinstance(value, dict):
        return None
    station_id = str(value.get("id") or value.get("stationuuid", "")).strip()
    name = re.sub(r"\s+", " ", str(value.get("name", ""))).strip()
    stream_url = str(value.get("stream_url") or value.get("url_resolved") or value.get("url") or "").strip()
    if not station_id or len(station_id) > 100 or not name or not stream_url or len(name) > 200 or len(stream_url) > 2048:
        return None
    try:
        bitrate = max(0, min(100000, int(value.get("bitrate", 0) or 0)))
    except (TypeError, ValueError):
        bitrate = 0
    return {
        "id": station_id,
        "name": name,
        "stream_url": stream_url,
        "country": str(value.get("country", "")).strip()[:100],
        "tags": str(value.get("tags", "")).strip()[:300],
        "codec": str(value.get("codec", "")).strip()[:40],
        "bitrate": bitrate,
    }


def search_directory(query):
    params = urlencode({"name": query, "limit": MAX_SEARCH_RESULTS, "order": "clickcount", "reverse": "true"})
    request = Request(
        RADIO_BROWSER_URL + "?" + params,
        headers={"User-Agent": "PiRadio-DAC/1.0", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=DIRECTORY_TIMEOUT_SECONDS) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise ValueError("Station directory response was too large")
        records = json.loads(payload)
        if not isinstance(records, list):
            raise ValueError("Station directory returned an unexpected response")
        return [station for station in (normalize_station(item) for item in records) if station]
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Station directory is unavailable: " + str(error))


def load_favorites(path):
    try:
        with Path(path).open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [station for station in (normalize_station(item) for item in data) if station][:MAX_FAVORITES]


def save_favorites(path, favorites):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(favorites, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def update_favorites(path, station_id=None, station=None):
    """Add, replace, or remove a favorite with atomic persistence."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _favorites_lock:
        lock_path = path.with_name(path.name + ".lock")
        with lock_path.open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                favorites = load_favorites(path)
                favorites = [item for item in favorites if item["id"] != station_id]
                if station is not None:
                    if len(favorites) >= MAX_FAVORITES:
                        raise ValueError("You can save up to 100 favorite stations")
                    favorites.append(station)
                save_favorites(path, favorites)
                return favorites
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
