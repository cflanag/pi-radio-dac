
from flask import Flask, jsonify, request, send_from_directory
from mpd import MPDClient
import feedparser
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = Flask(
    __name__,
    static_folder=str(FRONTEND_DIR),
    static_url_path=""
)

MPD_HOST = os.getenv("MPD_HOST", "127.0.0.1")
MPD_PORT = int(os.getenv("MPD_PORT", "6600"))
SUBSCRIPTIONS_FILE = Path(__file__).resolve().parent.parent / "podcast_subscriptions.json"
FEED_TIMEOUT_SECONDS = 8
MAX_FEED_BYTES = 2 * 1024 * 1024
EPISODE_DOWNLOAD_TIMEOUT_SECONDS = 30
MAX_EPISODE_BYTES = 500 * 1024 * 1024
EPISODE_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
PODCAST_MUSIC_DIR = Path("/var/lib/mpd/music/podcasts")
subscriptions_lock = threading.Lock()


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
    except FeedFetchError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError) as error:
        raise FeedFetchError("Could not retrieve feed: " + str(error))

    parsed = feedparser.parse(body)
    if not parsed.version:
        raise FeedFetchError("The response is not a valid RSS or Atom feed")
    return parsed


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
        client = get_mpd()
        return jsonify({
            "status": client.status(),
            "current": client.currentsong()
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
        client = get_mpd()

        if action == "play":
            client.play()
        elif action == "pause":
            client.pause(1)
        elif action == "stop":
            client.stop()
        elif action == "next":
            client.next()
        elif action == "previous":
            client.previous()
        else:
            return jsonify({"error": "Unknown action"}), 400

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

    client = None
    song_id = None
    try:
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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
