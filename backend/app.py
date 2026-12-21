
from flask import Flask, Response, jsonify, request, send_from_directory
from mpd import MPDClient
import feedparser
from contextlib import contextmanager
import fcntl
from hashlib import sha256
from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import shutil
from pathlib import Path
import socket
import tempfile
import threading
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid
try:
    from . import stations as station_directory
except ImportError:  # Direct `python backend/app.py` launch.
    import stations as station_directory

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = Flask(
    __name__,
    static_folder=str(FRONTEND_DIR),
    static_url_path=""
)

MPD_HOST = os.getenv("MPD_HOST", "127.0.0.1")
MPD_PORT = int(os.getenv("MPD_PORT", "6600"))
SUBSCRIPTIONS_FILE = Path(__file__).resolve().parent.parent / "podcast_subscriptions.json"
DOWNLOADS_METADATA_FILE = Path(__file__).resolve().parent.parent / "podcast_downloads.json"
PODCAST_REFRESH_STATE_FILE = Path(__file__).resolve().parent.parent / "podcast_refresh_state.json"
STATION_FAVORITES_FILE = Path(__file__).resolve().parent.parent / "station_favorites.json"
FEED_TIMEOUT_SECONDS = 8
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_ARTWORK_BYTES = 8 * 1024 * 1024
ARTWORK_TIMEOUT_SECONDS = 8
EPISODE_DOWNLOAD_TIMEOUT_SECONDS = 30
MAX_EPISODE_BYTES = 500 * 1024 * 1024
EPISODE_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
LOW_DISK_SPACE_MIN_BYTES = 1024 ** 3
PODCAST_MUSIC_DIR = Path("/var/lib/mpd/music/podcasts")
MPD_QUEUE_LOCK_FILE = Path(os.getenv(
    "MPD_QUEUE_LOCK_FILE",
    str(Path(__file__).resolve().parent.parent / ".mpd-queue.lock"),
))
RADIO_STATIONS = {
    "fip": {
        "name": "FIP",
        "stream_url": "https://icecast.radiofrance.fr/fip-hifi.aac",
    },
    "wwoz": {
        "name": "WWOZ",
        "stream_url": "https://wwoz-sc.streamguys1.com/wwoz-hi.mp3",
    },
}
subscriptions_lock = threading.Lock()
downloads_lock = threading.Lock()
podcast_refresh_state_lock = threading.Lock()


@contextmanager
def mpd_queue_lock():
    """Serialize MPD queue operations across threads and Gunicorn workers."""
    MPD_QUEUE_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(MPD_QUEUE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def station_for_stream(stream_uri):
    for station_id, station in RADIO_STATIONS.items():
        if station["stream_url"] == stream_uri:
            return {"id": station_id, "name": station["name"]}
    for station in station_directory.load_favorites(STATION_FAVORITES_FILE):
        if station["stream_url"] == stream_uri:
            return {"id": station["id"], "name": station["name"]}
    return None


class InvalidFeedURL(ValueError):
    pass


class FeedFetchError(ValueError):
    pass


def validate_feed_url(url):
    if not isinstance(url, str) or not url.strip():
        raise InvalidFeedURL("A feed_url is required")

    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        raise InvalidFeedURL("Feed URL is malformed")
    if parsed.scheme.lower() not in ("http", "https"):
        raise InvalidFeedURL("Feed URLs must use HTTP or HTTPS")
    if not parsed.hostname or parsed.username or parsed.password:
        raise InvalidFeedURL("Feed URL must include a valid host and no credentials")
    if port is not None and not 1 <= port <= 65535:
        raise InvalidFeedURL("Feed URL has an invalid port")

    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise InvalidFeedURL("Localhost feed URLs are not allowed")
    try:
        addresses = {ipaddress.ip_address(hostname)}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(result[4][0])
                for result in socket.getaddrinfo(hostname, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
            }
        except (OSError, ValueError):
            raise InvalidFeedURL("Feed host could not be resolved")
    if not addresses or any(not address.is_global for address in addresses):
        raise InvalidFeedURL("Feed URLs must point to a public host")

    return parsed.geturl()


class SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            validate_feed_url(newurl)
        except InvalidFeedURL as error:
            raise FeedFetchError(str(error))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_feed(url):
    safe_url = validate_feed_url(url)
    opener = build_opener(SafeRedirectHandler())
    feed_request = Request(safe_url, headers={"User-Agent": "PiRadio-DAC/1.0", "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"})
    try:
        with opener.open(feed_request, timeout=FEED_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_FEED_BYTES + 1)
            if len(body) > MAX_FEED_BYTES:
                raise FeedFetchError("Feed exceeds the 2 MiB response limit")
            effective_url = response.geturl()
    except FeedFetchError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError) as error:
        raise FeedFetchError("Could not retrieve feed: " + str(error))

    parsed = feedparser.parse(body)
    if not parsed.version:
        raise FeedFetchError("The response is not a valid RSS or Atom feed")
    parsed["href"] = effective_url
    return parsed


def podcast_artwork_url(parsed_feed, feed_url=None):
    """Return a public feed-level artwork URL, if the feed provides one."""
    feed = parsed_feed.get("feed", {}) if hasattr(parsed_feed, "get") else getattr(parsed_feed, "feed", {})
    if not hasattr(feed, "get"):
        return None
    effective_feed_url = (
        parsed_feed.get("href") if hasattr(parsed_feed, "get") else getattr(parsed_feed, "href", None)
    ) or feed_url
    candidates = []
    for key in ("itunes_image", "image", "logo", "icon"):
        image = feed.get(key)
        if isinstance(image, str):
            candidates.append(image)
        elif hasattr(image, "get"):
            candidates.append(image.get("href") or image.get("url"))

    for candidate in candidates:
        if not candidate:
            continue
        try:
            resolved_url = urljoin(effective_feed_url, candidate) if effective_feed_url else candidate
            return validate_feed_url(resolved_url)
        except InvalidFeedURL:
            continue
    return None


def update_subscription_artwork(subscription_id, feed_url, artwork_url):
    """Persist discovered artwork without changing legacy subscription fields."""
    if not artwork_url:
        return
    with subscriptions_lock:
        subscriptions = load_subscriptions()
        changed = False
        for subscription in subscriptions:
            if (isinstance(subscription, dict)
                    and subscription.get("id") == subscription_id
                    and subscription.get("feed_url") == feed_url
                    and subscription.get("artwork_url") != artwork_url):
                subscription["artwork_url"] = artwork_url
                changed = True
                break
        if changed:
            save_subscriptions(subscriptions)


def fetch_artwork(url):
    """Fetch a bounded image response, revalidating the URL and every redirect."""
    safe_url = validate_feed_url(url)
    opener = build_opener(SafeRedirectHandler())
    artwork_request = Request(safe_url, headers={"User-Agent": "PiRadio-DAC/1.0", "Accept": "image/*"})
    try:
        with opener.open(artwork_request, timeout=ARTWORK_TIMEOUT_SECONDS) as response:
            content_type = response.headers.get_content_type().lower()
            if content_type not in {"image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"}:
                raise FeedFetchError("Artwork response is not a supported image")
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    declared_length = int(content_length)
                except ValueError:
                    declared_length = None
                if declared_length is not None and declared_length > MAX_ARTWORK_BYTES:
                    raise FeedFetchError("Artwork exceeds the 8 MiB response limit")
            body = response.read(MAX_ARTWORK_BYTES + 1)
            if len(body) > MAX_ARTWORK_BYTES:
                raise FeedFetchError("Artwork exceeds the 8 MiB response limit")
            if not body:
                raise FeedFetchError("Artwork response is empty")
            if not image_bytes_match_type(body, content_type):
                raise FeedFetchError("Artwork bytes do not match the declared image type")
            return body, content_type
    except FeedFetchError:
        raise
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError) as error:
        raise FeedFetchError("Could not retrieve artwork: " + str(error))


def image_bytes_match_type(body, content_type):
    """Reject image responses whose initial bytes do not match their MIME type."""
    if content_type == "image/jpeg":
        return body.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return body.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/gif":
        return body.startswith((b"GIF87a", b"GIF89a"))
    if content_type == "image/webp":
        return len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    if content_type == "image/avif":
        return len(body) >= 12 and body[4:8] == b"ftyp" and body[8:12] in {b"avif", b"avis"}
    return False


def download_episode(audio_url, subscription_id, episode_id):
    """Download an MP3 atomically and return its MPD library-relative path."""
    safe_audio_url = validate_feed_url(audio_url)
    try:
        safe_subscription_id = str(uuid.UUID(subscription_id))
    except (ValueError, TypeError, AttributeError):
        raise FeedFetchError("Invalid podcast subscription ID")

    # Quote feed-provided IDs so they remain a single filename component.
    safe_episode_id = quote(str(episode_id), safe="-_.~")
    if safe_episode_id in ("", ".", ".."):
        safe_episode_id = sha256(str(episode_id).encode("utf-8")).hexdigest()
    if len(safe_episode_id.encode("utf-8")) > 180:
        safe_episode_id = sha256(str(episode_id).encode("utf-8")).hexdigest()

    relative_path = Path("podcasts") / safe_subscription_id / (safe_episode_id + ".mp3")
    destination = PODCAST_MUSIC_DIR / safe_subscription_id / (safe_episode_id + ".mp3")
    temp_path = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_file() and not destination.is_symlink():
            existing_size = destination.stat().st_size
            if 0 < existing_size <= MAX_EPISODE_BYTES:
                return relative_path.as_posix(), False

        episode_request = Request(safe_audio_url, headers={"User-Agent": "Mozilla/5.0"})
        opener = build_opener(SafeRedirectHandler())
        with opener.open(episode_request, timeout=EPISODE_DOWNLOAD_TIMEOUT_SECONDS) as response:
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    content_length_bytes = int(content_length)
                except ValueError:
                    content_length_bytes = None
                if content_length_bytes is not None and content_length_bytes > MAX_EPISODE_BYTES:
                    raise FeedFetchError("Episode exceeds the 500 MB download limit")

            response_type = response.headers.get_content_type().lower()
            if response_type not in (
                "audio/mpeg", "audio/mp3", "audio/x-mp3", "application/octet-stream"
            ):
                raise FeedFetchError("Episode audio is not an MP3")

            with tempfile.NamedTemporaryFile(
                mode="wb", dir=destination.parent,
                prefix="." + safe_episode_id + ".", suffix=".part", delete=False
            ) as output:
                temp_path = Path(output.name)
                total_bytes = 0
                while True:
                    chunk = response.read(EPISODE_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_EPISODE_BYTES:
                        raise FeedFetchError("Episode exceeds the 500 MB download limit")
                    output.write(chunk)

        if total_bytes == 0:
            raise FeedFetchError("Episode download was empty")
        os.chmod(temp_path, 0o640)
        os.replace(temp_path, destination)
        temp_path = None
        return relative_path.as_posix(), True
    except FeedFetchError:
        raise
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError) as error:
        raise FeedFetchError("Could not download episode: " + str(error))
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def load_subscriptions():
    try:
        with SUBSCRIPTIONS_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, list):
            raise ValueError("Subscription data must be a list")
        return data
    except FileNotFoundError:
        return []


def save_subscriptions(subscriptions):
    SUBSCRIPTIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=SUBSCRIPTIONS_FILE.parent, delete=False) as file:
        json.dump(subscriptions, file, ensure_ascii=False, indent=2)
        temp_path = Path(file.name)
    os.replace(temp_path, SUBSCRIPTIONS_FILE)


def load_podcast_refresh_state():
    try:
        with PODCAST_REFRESH_STATE_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise ValueError("Podcast refresh state must be an object")
        return data
    except FileNotFoundError:
        return {}


def save_podcast_refresh_state(state):
    PODCAST_REFRESH_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PODCAST_REFRESH_STATE_FILE.parent, delete=False) as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
        temp_path = Path(file.name)
    os.replace(temp_path, PODCAST_REFRESH_STATE_FILE)


def load_download_metadata():
    try:
        with DOWNLOADS_METADATA_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise ValueError("Download metadata must be an object")
        return data
    except FileNotFoundError:
        return {}


def save_download_metadata(metadata):
    DOWNLOADS_METADATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=DOWNLOADS_METADATA_FILE.parent, delete=False) as file:
        json.dump(metadata, file, ensure_ascii=False, indent=2)
        temp_path = Path(file.name)
    os.replace(temp_path, DOWNLOADS_METADATA_FILE)


def download_id_for_path(relative_path):
    return sha256(relative_path.encode("utf-8")).hexdigest()


def podcast_downloads():
    root = PODCAST_MUSIC_DIR.resolve()
    with downloads_lock:
        metadata = load_download_metadata()
    downloads = []
    if not root.is_dir():
        return downloads
    for path in root.rglob("*.mp3"):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve(strict=True)
            relative_to_root = resolved.relative_to(root)
            relative_path = (Path("podcasts") / relative_to_root).as_posix()
            stat = resolved.stat()
            if not 0 < stat.st_size <= MAX_EPISODE_BYTES:
                continue
        except (OSError, ValueError):
            continue
        download_id = download_id_for_path(relative_path)
        saved = metadata.get(download_id, {})
        if not isinstance(saved, dict):
            saved = {}
        downloads.append({
            "download_id": download_id,
            "title": saved.get("title") or "Unknown episode",
            "podcast_name": saved.get("podcast_name") or "",
            "episode_id": saved.get("episode_id"),
            "subscription_id": saved.get("subscription_id"),
            "relative_path": relative_path,
            "file_size": stat.st_size,
            "download_date": saved.get("download_date") or datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        })
    downloads.sort(key=lambda item: item["download_date"] or "", reverse=True)
    return downloads


def podcast_storage_summary(downloads):
    podcast_bytes = sum(episode["file_size"] for episode in downloads)
    storage_path = PODCAST_MUSIC_DIR
    while True:
        try:
            if storage_path.is_dir():
                break
        except OSError:
            pass
        parent = storage_path.parent
        if parent == storage_path:
            return {
                "available": False,
                "podcast_bytes": podcast_bytes,
                "filesystem_total_bytes": None,
                "filesystem_used_bytes": None,
                "filesystem_free_bytes": None,
                "low_space": False,
                "low_space_threshold_bytes": None,
                "error": "Filesystem storage information is unavailable.",
            }
        storage_path = parent

    try:
        usage = shutil.disk_usage(storage_path)
    except OSError:
        return {
            "available": False,
            "podcast_bytes": podcast_bytes,
            "filesystem_total_bytes": None,
            "filesystem_used_bytes": None,
            "filesystem_free_bytes": None,
            "low_space": False,
            "low_space_threshold_bytes": None,
            "error": "Filesystem storage information is unavailable.",
        }

    threshold = max(LOW_DISK_SPACE_MIN_BYTES, int(usage.total * 0.10))
    return {
        "available": True,
        "podcast_bytes": podcast_bytes,
        "filesystem_total_bytes": usage.total,
        "filesystem_used_bytes": usage.used,
        "filesystem_free_bytes": usage.free,
        "low_space": usage.free < threshold,
        "low_space_threshold_bytes": threshold,
        "error": None,
    }


def resolve_download(download_id):
    if not re.fullmatch(r"[a-f0-9]{64}", download_id or ""):
        return None
    item = next((entry for entry in podcast_downloads() if entry["download_id"] == download_id), None)
    if not item:
        return None
    root = PODCAST_MUSIC_DIR.resolve()
    candidate = (root / Path(item["relative_path"]).relative_to("podcasts")).resolve(strict=True)
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if candidate.is_symlink() or not candidate.is_file():
        return None
    return item, candidate


def episode_from_entry(entry):
    enclosure_url = None
    for link in entry.get("links", []):
        if link.get("rel") == "enclosure" and link.get("href"):
            enclosure_url = link["href"]
            break
    enclosures = entry.get("enclosures", [])
    if not enclosure_url and enclosures:
        enclosure_url = enclosures[0].get("href")

    publication_date = entry.get("published") or entry.get("updated")
    return {
        "id": entry.get("id") or entry.get("guid") or enclosure_url,
        "title": entry.get("title") or "Untitled episode",
        "published": publication_date,
        "audio_url": enclosure_url,
    }


def unique_episodes_from_entries(entries):
    episodes = []
    seen_ids = set()
    for entry in entries:
        if not isinstance(entry, dict) and not hasattr(entry, "get"):
            continue
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        identifiers = {
            identifier for identifier in (entry.get("id"), entry.get("guid"))
            if isinstance(identifier, str) and identifier
        }
        if identifiers and identifiers.intersection(seen_ids):
            continue
        episode = episode_from_entry(entry)
        if not episode.get("id"):
            continue
        seen_ids.update(identifiers)
        episodes.append(episode)
    return episodes


def get_subscription(subscription_id):
    with subscriptions_lock:
        subscriptions = load_subscriptions()
    return next((item for item in subscriptions if item.get("id") == subscription_id), None)


def get_mpd():
    client = MPDClient()
    client.timeout = 3
    client.idletimeout = None
    client.connect(MPD_HOST, MPD_PORT)
    return client


def ensure_podcast_episode_indexed(client, playback_path, was_downloaded):
    """Update the podcasts database if needed and wait for MPD to finish."""
    if not was_downloaded and client.find("file", playback_path):
        return

    client.update("podcasts")
    while client.status().get("updating_db") is not None:
        # MPD emits an update event when its asynchronous database job finishes.
        # Recheck status after each event because an earlier start event may be pending.
        client.idle("update")

    if not client.find("file", playback_path):
        raise RuntimeError(
            "MPD database update finished, but the episode was not indexed: " + playback_path
        )


@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")

@app.route("/api/status")
def status():
    client = None
    try:
        with mpd_queue_lock():
            client = get_mpd()
            current = client.currentsong()
            return jsonify({
                "status": client.status(),
                "current": current,
                "station": station_for_stream(current.get("file")),
            })
    except Exception as error:
        return jsonify({"error": str(error)}), 503
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/control/<action>", methods=["POST"])
def control(action):
    client = None
    try:
        if action not in {"play", "pause", "stop", "next", "previous"}:
            return jsonify({"error": "Unknown action"}), 400

        with mpd_queue_lock():
            client = get_mpd()
            if action == "play":
                client.play()
            elif action == "pause":
                client.pause(1)
            elif action == "stop":
                client.stop()
            elif action == "next":
                client.next()
            else:
                client.previous()

        return jsonify({"success": True})
    except Exception as error:
        return jsonify({"error": str(error)}), 503
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/stations/<station_id>/play", methods=["POST"])
def play_station(station_id):
    station = RADIO_STATIONS.get(station_id)
    if station is None:
        return jsonify({"error": "Unknown station"}), 404

    client = None
    try:
        with mpd_queue_lock():
            client = get_mpd()
            client.clear()
            song_id = client.addid(station["stream_url"])
            client.playid(song_id)
        return jsonify({
            "success": True,
            "station": {"id": station_id, "name": station["name"]},
        })
    except Exception as error:
        return jsonify({"error": "Could not start station: " + str(error)}), 502
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/stations/search")
def search_stations():
    query = request.args.get("q", "").strip()
    if len(query) < 2 or len(query) > 80:
        return jsonify({"error": "Enter between 2 and 80 characters to search."}), 400
    try:
        return jsonify({"stations": station_directory.search_directory(query)})
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 502


@app.route("/api/stations/favorites", methods=["GET", "POST"])
def station_favorites():
    if request.method == "GET":
        return jsonify({"favorites": station_directory.load_favorites(STATION_FAVORITES_FILE)})

    station = station_directory.normalize_station(request.get_json(silent=True))
    if station is None:
        return jsonify({"error": "Station details are incomplete."}), 400
    try:
        station["stream_url"] = validate_feed_url(station["stream_url"])
    except InvalidFeedURL as error:
        return jsonify({"error": str(error)}), 400
    try:
        favorites = station_directory.update_favorites(
            STATION_FAVORITES_FILE, station_id=station["id"], station=station
        )
        return jsonify({"favorites": favorites, "station": station}), 201
    except (OSError, ValueError) as error:
        return jsonify({"error": str(error)}), 400


@app.route("/api/stations/favorites/<station_id>", methods=["DELETE"])
def remove_station_favorite(station_id):
    try:
        favorites = station_directory.update_favorites(STATION_FAVORITES_FILE, station_id=station_id)
        return jsonify({"favorites": favorites})
    except OSError as error:
        return jsonify({"error": "Could not save favorites: " + str(error)}), 500


@app.route("/api/stations/play", methods=["POST"])
def play_directory_station():
    station = station_directory.normalize_station(request.get_json(silent=True))
    if station is None:
        return jsonify({"error": "Station details are incomplete."}), 400
    try:
        stream_url = validate_feed_url(station["stream_url"])
    except InvalidFeedURL as error:
        return jsonify({"error": str(error)}), 400
    client = None
    try:
        with mpd_queue_lock():
            client = get_mpd()
            client.clear()
            song_id = client.addid(stream_url)
            client.playid(song_id)
        return jsonify({"success": True, "station": {"id": station["id"], "name": station["name"]}})
    except Exception as error:
        return jsonify({"error": "Could not start station: " + str(error)}), 502
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/volume", methods=["POST"])
def volume():
    client = None
    try:
        value = int(request.json["volume"])
        value = max(0, min(100, value))

        client = get_mpd()
        client.setvol(value)

        return jsonify({"volume": value})
    except Exception as error:
        return jsonify({"error": str(error)}), 400
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/podcasts/subscriptions", methods=["GET", "POST"])
def podcast_subscriptions():
    if request.method == "GET":
        try:
            with subscriptions_lock:
                subscriptions = load_subscriptions()
            with podcast_refresh_state_lock:
                refresh_state = load_podcast_refresh_state()
            for subscription in subscriptions:
                if isinstance(subscription, dict):
                    subscription["last_successful_refresh"] = refresh_state.get(subscription.get("id"))
            return jsonify({"subscriptions": subscriptions})
        except (OSError, ValueError, json.JSONDecodeError) as error:
            return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400
    feed_url = payload.get("feed_url")
    try:
        parsed_feed = fetch_feed(feed_url)
        safe_url = validate_feed_url(feed_url)
    except InvalidFeedURL as error:
        return jsonify({"error": str(error)}), 400
    except FeedFetchError as error:
        return jsonify({"error": str(error)}), 422

    subscription = {
        "id": str(uuid.uuid4()),
        "title": parsed_feed.feed.get("title") or safe_url,
        "feed_url": safe_url,
    }
    artwork_url = podcast_artwork_url(parsed_feed, safe_url)
    if artwork_url:
        subscription["artwork_url"] = artwork_url
    try:
        with subscriptions_lock:
            subscriptions = load_subscriptions()
            existing = next((item for item in subscriptions if item.get("feed_url") == safe_url), None)
            if existing:
                return jsonify({"subscription": existing, "already_subscribed": True}), 200
            subscriptions.append(subscription)
            save_subscriptions(subscriptions)
        return jsonify({"subscription": subscription}), 201
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not save subscription: " + str(error)}), 500


@app.route("/api/podcasts/subscriptions/<subscription_id>", methods=["DELETE"])
def remove_podcast_subscription(subscription_id):
    try:
        uuid.UUID(subscription_id)
    except (ValueError, TypeError, AttributeError):
        return jsonify({"error": "Invalid podcast subscription ID"}), 400

    try:
        with subscriptions_lock:
            subscriptions = load_subscriptions()
            remaining = [item for item in subscriptions if item.get("id") != subscription_id]
            if len(remaining) == len(subscriptions):
                return jsonify({"error": "Podcast subscription not found"}), 404
            save_subscriptions(remaining)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not remove podcast subscription: " + str(error)}), 500

    return jsonify({"success": True, "subscription_id": subscription_id})


@app.route("/api/podcasts/subscriptions/refresh", methods=["POST"])
def refresh_podcast_subscriptions():
    try:
        with subscriptions_lock:
            subscriptions = load_subscriptions()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500

    results = []
    successful_timestamps = {}
    for subscription in subscriptions:
        if not isinstance(subscription, dict):
            continue
        subscription_id = subscription.get("id")
        podcast_name = subscription.get("title") or subscription.get("feed_url") or "Unknown podcast"
        result = {
            "subscription_id": subscription_id,
            "podcast_name": podcast_name,
            "episodes": [],
            "last_successful_refresh": None,
            "error": None,
        }
        try:
            parsed_feed = fetch_feed(subscription.get("feed_url"))
            result["episodes"] = unique_episodes_from_entries(parsed_feed.entries)
            artwork_url = podcast_artwork_url(parsed_feed, subscription.get("feed_url"))
            if artwork_url:
                try:
                    update_subscription_artwork(subscription_id, subscription.get("feed_url"), artwork_url)
                except (OSError, ValueError, json.JSONDecodeError):
                    # Artwork persistence must not turn a successful feed refresh into a failure.
                    pass
            timestamp = datetime.now(timezone.utc).isoformat()
            successful_timestamps[subscription_id] = timestamp
            result["last_successful_refresh"] = timestamp
        except Exception as error:
            result["error"] = str(error) or "Could not retrieve this podcast feed"
        results.append(result)

    try:
        with podcast_refresh_state_lock:
            refresh_state = load_podcast_refresh_state()
            refresh_state.update(successful_timestamps)
            if successful_timestamps:
                save_podcast_refresh_state(refresh_state)
            for result in results:
                if result["last_successful_refresh"] is None:
                    result["last_successful_refresh"] = refresh_state.get(result["subscription_id"])
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not save podcast refresh times: " + str(error)}), 500

    return jsonify({
        "results": results,
        "refreshed": len(successful_timestamps),
        "feed_errors": sum(1 for result in results if result["error"]),
    })


@app.route("/api/podcasts/subscriptions/<subscription_id>/artwork")
def podcast_subscription_artwork(subscription_id):
    try:
        uuid.UUID(subscription_id)
    except (ValueError, TypeError, AttributeError):
        return jsonify({"error": "Invalid podcast subscription ID"}), 400

    try:
        subscription = get_subscription(subscription_id)
    except (OSError, ValueError, AttributeError) as error:
        return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500
    if not subscription:
        return jsonify({"error": "Podcast subscription not found"}), 404

    artwork_url = subscription.get("artwork_url")
    if not artwork_url:
        return jsonify({"error": "Podcast artwork is unavailable"}), 404
    try:
        image_data, content_type = fetch_artwork(artwork_url)
    except InvalidFeedURL:
        return jsonify({"error": "Podcast artwork is unavailable"}), 404
    except FeedFetchError as error:
        return jsonify({"error": str(error)}), 502
    return Response(
        image_data,
        content_type=content_type,
        headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@app.route("/api/podcasts/subscriptions/<subscription_id>/episodes", methods=["GET"])
def podcast_episodes(subscription_id):
    try:
        subscription = get_subscription(subscription_id)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500
    if not subscription:
        return jsonify({"error": "Podcast subscription not found"}), 404

    try:
        parsed_feed = fetch_feed(subscription.get("feed_url"))
    except InvalidFeedURL as error:
        return jsonify({"error": str(error)}), 422
    except FeedFetchError as error:
        return jsonify({"error": str(error)}), 502

    episodes = [episode_from_entry(entry) for entry in parsed_feed.entries]
    return jsonify({"subscription_id": subscription_id, "episodes": episodes})


@app.route("/api/podcasts/subscriptions/<subscription_id>/play", methods=["POST"])
def play_podcast_episode(subscription_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400
    episode_id = payload.get("episode_id")
    if not isinstance(episode_id, str) or not episode_id:
        return jsonify({"error": "An episode_id is required"}), 400

    try:
        subscription = get_subscription(subscription_id)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500
    if not subscription:
        return jsonify({"error": "Podcast subscription not found"}), 404

    try:
        parsed_feed = fetch_feed(subscription.get("feed_url"))
    except InvalidFeedURL as error:
        return jsonify({"error": str(error)}), 422
    except FeedFetchError as error:
        return jsonify({"error": str(error)}), 502

    selected = next((entry for entry in parsed_feed.entries
                     if episode_from_entry(entry).get("id") == episode_id), None)
    if selected is None:
        return jsonify({"error": "Episode was not found in the current feed"}), 404

    episode = episode_from_entry(selected)
    audio_url = episode.get("audio_url")
    if not audio_url:
        return jsonify({"error": "Episode has no audio enclosure"}), 422
    try:
        audio_url = validate_feed_url(audio_url)
    except InvalidFeedURL as error:
        return jsonify({"error": "Unsupported audio URL: " + str(error)}), 422

    media_type = next((link.get("type") for link in selected.get("links", [])
                       if link.get("rel") == "enclosure" and link.get("href") == audio_url), None)
    if media_type and not media_type.lower().startswith("audio/"):
        return jsonify({"error": "Episode enclosure is not an audio URL"}), 422

    try:
        playback_path, was_downloaded = download_episode(audio_url, subscription_id, episode_id)
    except FeedFetchError as error:
        return jsonify({"error": str(error)}), 502

    download_id = download_id_for_path(playback_path)
    destination = PODCAST_MUSIC_DIR / Path(playback_path).relative_to("podcasts")
    try:
        with downloads_lock:
            metadata = load_download_metadata()
            previous_metadata = metadata.get(download_id, {})
            if not isinstance(previous_metadata, dict):
                previous_metadata = {}
            metadata[download_id] = {
                "title": episode.get("title") or "Unknown episode",
                "podcast_name": subscription.get("title") or "",
                "episode_id": episode_id,
                "subscription_id": subscription_id,
                "relative_path": playback_path,
                "file_size": destination.stat().st_size,
                "download_date": previous_metadata.get("download_date") or (
                    datetime.now(timezone.utc).isoformat() if was_downloaded
                    else datetime.fromtimestamp(destination.stat().st_mtime, timezone.utc).isoformat()
                ),
            }
            save_download_metadata(metadata)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Episode was saved but its library metadata could not be saved: " + str(error)}), 500

    client = None
    song_id = None
    try:
        with mpd_queue_lock():
            client = get_mpd()
            ensure_podcast_episode_indexed(client, playback_path, was_downloaded)
            song_id = client.addid(playback_path)
            client.playid(song_id)
        return jsonify({
            "success": True,
            "episode": episode,
            "playback_path": playback_path,
            "mpd_song_id": song_id,
        })
    except Exception as error:
        if client and song_id is not None:
            try:
                with mpd_queue_lock():
                    client.deleteid(song_id)
            except Exception:
                pass
        return jsonify({"error": "MPD could not index or play this podcast episode: " + str(error)}), 502
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/podcasts/downloads", methods=["GET"])
def list_podcast_downloads():
    try:
        downloads = podcast_downloads()
        return jsonify({
            "downloads": downloads,
            "storage": podcast_storage_summary(downloads),
        })
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not list downloaded episodes: " + str(error)}), 500


@app.route("/api/podcasts/downloads/recover", methods=["POST"])
def recover_podcast_download_metadata():
    """Fill missing library metadata using exact IDs from current subscription feeds."""
    counts = {"scanned": 0, "recovered": 0, "unmatched": 0, "skipped": 0, "feed_errors": 0}
    root = PODCAST_MUSIC_DIR.resolve()
    if not root.is_dir():
        return jsonify(counts)

    try:
        with subscriptions_lock:
            subscriptions = load_subscriptions()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not read subscriptions: " + str(error)}), 500

    try:
        with downloads_lock:
            existing_metadata = load_download_metadata()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not read download metadata: " + str(error)}), 500

    def is_known(value, placeholders):
        return isinstance(value, str) and bool(value.strip()) and value.strip() not in placeholders

    def is_valid_file_size(value):
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    def is_valid_download_date(value):
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return True
        except ValueError:
            return False

    def needs_recovery(record):
        if not isinstance(record, dict):
            record = {}
        return not (
            is_known(record.get("title"), {"Unknown episode", "Untitled episode"})
            and is_known(record.get("podcast_name"), {"Unknown podcast"})
            and is_known(record.get("episode_id"), set())
            and is_known(record.get("subscription_id"), set())
            and is_known(record.get("relative_path"), set())
            and is_valid_file_size(record.get("file_size"))
            and is_valid_download_date(record.get("download_date"))
        )

    subscriptions_by_id = {}
    for subscription in subscriptions:
        if not isinstance(subscription, dict):
            continue
        try:
            subscription_id = str(uuid.UUID(subscription.get("id", "")))
        except (ValueError, TypeError, AttributeError):
            continue
        subscriptions_by_id[subscription_id] = subscription

    candidates = []
    try:
        paths = list(root.rglob("*.mp3"))
    except OSError:
        paths = []
    for path in paths:
        try:
            if path.is_symlink() or not path.is_file():
                counts["skipped"] += 1
                continue
            resolved = path.resolve(strict=True)
            relative = resolved.relative_to(root)
            stat = resolved.stat()
            if not 0 < stat.st_size <= MAX_EPISODE_BYTES:
                counts["skipped"] += 1
                continue
            if len(relative.parts) != 2 or relative.suffix.lower() != ".mp3":
                counts["skipped"] += 1
                continue
            subscription_id = str(uuid.UUID(relative.parts[0]))
            episode_id = unquote(relative.stem)
            if not episode_id or episode_id in (".", ".."):
                counts["skipped"] += 1
                continue
            counts["scanned"] += 1
            relative_path = (Path("podcasts") / relative).as_posix()
            download_id = download_id_for_path(relative_path)
            if not needs_recovery(existing_metadata.get(download_id, {})):
                continue
            subscription = subscriptions_by_id.get(subscription_id)
            if not subscription:
                counts["unmatched"] += 1
                continue
            candidates.append({
                "download_id": download_id,
                "relative_path": relative_path,
                "subscription_id": subscription_id,
                "episode_id": episode_id,
                "file_size": stat.st_size,
                "download_date": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            })
        except (OSError, ValueError):
            counts["skipped"] += 1

    feeds = {}
    for subscription in subscriptions_by_id.values():
        sid = str(uuid.UUID(subscription["id"]))
        if not any(item["subscription_id"] == sid for item in candidates):
            continue
        try:
            feed = fetch_feed(subscription.get("feed_url"))
            index = {}
            for entry in feed.entries:
                identifiers = (entry.get("id"), entry.get("guid"))
                for identifier in identifiers:
                    if isinstance(identifier, str) and identifier:
                        index.setdefault(identifier, []).append(entry)
            feeds[sid] = (subscription, index)
        except Exception as error:
            # A failure for one subscription must not block other feeds from recovering.
            feeds[sid] = error
            counts["feed_errors"] += 1

    recovered_updates = []
    for candidate in candidates:
        feed_info = feeds.get(candidate["subscription_id"])
        if isinstance(feed_info, Exception) or feed_info is None:
            counts["unmatched"] += 1
            continue
        subscription, index = feed_info
        matches = index.get(candidate["episode_id"], [])
        # The same entry can expose the same value as both id and guid; count entries, not fields.
        unique_entries = {id(entry): entry for entry in matches}
        if len(unique_entries) != 1:
            counts["unmatched"] += 1
            continue
        entry = next(iter(unique_entries.values()))
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            counts["unmatched"] += 1
            continue
        recovered_updates.append((candidate, title.strip(), subscription.get("title") or ""))

    try:
        with downloads_lock:
            metadata = load_download_metadata()
            for candidate, title, podcast_name in recovered_updates:
                record = metadata.get(candidate["download_id"], {})
                if not isinstance(record, dict):
                    record = {}
                record = dict(record)
                changed = False
                if not is_known(record.get("title"), {"Unknown episode", "Untitled episode"}):
                    record["title"] = title
                    changed = True
                if not is_known(record.get("podcast_name"), {"Unknown podcast"}):
                    record["podcast_name"] = podcast_name
                    changed = True
                for field in ("episode_id", "subscription_id", "relative_path"):
                    if not is_known(record.get(field), set()):
                        record[field] = candidate[field]
                        changed = True
                if not is_valid_file_size(record.get("file_size")):
                    record["file_size"] = candidate["file_size"]
                    changed = True
                if not is_valid_download_date(record.get("download_date")):
                    record["download_date"] = candidate["download_date"]
                    changed = True
                if changed:
                    metadata[candidate["download_id"]] = record
                    counts["recovered"] += 1
            if counts["recovered"]:
                save_download_metadata(metadata)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": "Could not save recovered metadata: " + str(error)}), 500

    return jsonify(counts)


@app.route("/api/podcasts/downloads/<download_id>/play", methods=["POST"])
def play_downloaded_episode(download_id):
    try:
        resolved = resolve_download(download_id)
    except (OSError, ValueError):
        resolved = None
    if not resolved:
        return jsonify({"error": "Downloaded episode was not found"}), 404
    item, _path = resolved
    client = None
    song_id = None
    try:
        with mpd_queue_lock():
            client = get_mpd()
            ensure_podcast_episode_indexed(client, item["relative_path"], False)
            song_id = client.addid(item["relative_path"])
            client.playid(song_id)
        return jsonify({"success": True, "download_id": download_id, "mpd_song_id": song_id})
    except Exception as error:
        if client and song_id is not None:
            try:
                with mpd_queue_lock():
                    client.deleteid(song_id)
            except Exception:
                pass
        return jsonify({"error": "MPD could not play this downloaded episode: " + str(error)}), 502
    finally:
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass


@app.route("/api/podcasts/downloads/<download_id>", methods=["DELETE"])
def delete_downloaded_episode(download_id):
    try:
        resolved = resolve_download(download_id)
    except (OSError, ValueError):
        resolved = None
    if not resolved:
        return jsonify({"success": False, "deleted": False, "error": "Downloaded episode was not found"}), 404
    item, path = resolved
    client = None
    file_deleted = False
    metadata_deleted = False
    metadata_error = None
    mpd_update_error = None

    def close_client():
        if client:
            try:
                client.close()
                client.disconnect()
            except Exception:
                pass

    try:
        with mpd_queue_lock():
            client = get_mpd()
            current = client.currentsong()
            if current.get("file") == item["relative_path"]:
                client.stop()
            for queued in client.playlistinfo():
                if queued.get("file") == item["relative_path"] and queued.get("id"):
                    client.deleteid(queued["id"])
            with downloads_lock:
                metadata = load_download_metadata()
                path.unlink()
                file_deleted = True
                metadata.pop(download_id, None)
                try:
                    save_download_metadata(metadata)
                    metadata_deleted = True
                except Exception as error:
                    metadata_error = str(error)
    except FileNotFoundError:
        if not file_deleted:
            close_client()
            return jsonify({"success": False, "deleted": False, "error": "Downloaded episode file is missing"}), 404
    except Exception as error:
        if not file_deleted:
            close_client()
            return jsonify({
                "success": False,
                "deleted": False,
                "error": "Could not delete downloaded episode: " + str(error),
            }), 502

    if file_deleted:
        try:
            client.update("podcasts")
        except Exception as error:
            mpd_update_error = str(error)

    warnings = []
    if metadata_error:
        warnings.append("The episode file was deleted, but its metadata could not be removed: " + metadata_error)
    if mpd_update_error:
        warnings.append("The episode file was deleted, but MPD could not refresh its podcast database: " + mpd_update_error)
    response = jsonify({
        "success": file_deleted,
        "deleted": file_deleted,
        "metadata_deleted": metadata_deleted,
        "mpd_update": "failed" if mpd_update_error else "requested",
        "mpd_needs_attention": bool(mpd_update_error),
        "warning": " ".join(warnings) if warnings else None,
        "download_id": download_id,
    })
    close_client()
    return response


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
