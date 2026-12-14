
from flask import Flask, jsonify, request, send_from_directory
from mpd import MPDClient
import os
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = Flask(
    __name__,
    static_folder=str(FRONTEND_DIR),
    static_url_path=""
)

MPD_HOST = os.getenv("MPD_HOST", "127.0.0.1")
MPD_PORT = int(os.getenv("MPD_PORT", "6600"))


def get_mpd():
    client = MPDClient()
    client.timeout = 3
    client.idletimeout = None
    client.connect(MPD_HOST, MPD_PORT)
    return client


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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
