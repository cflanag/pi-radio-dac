from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import app as backend


class FakeMPD:
    def __init__(self):
        self.commands = []

    def clear(self):
        self.commands.append(("clear",))

    def addid(self, stream):
        self.commands.append(("addid", stream))
        return "12"

    def playid(self, song_id):
        self.commands.append(("playid", song_id))

    def close(self):
        pass

    def disconnect(self):
        pass


class StationDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "favorites.json"
        self.client = backend.app.test_client()
        self.path_patch = patch.object(backend, "STATION_FAVORITES_FILE", self.path)
        self.path_patch.start()
        self.lock_patch = patch.object(backend, "MPD_QUEUE_LOCK_FILE", Path(self.temp.name) / "queue.lock")
        self.lock_patch.start()
        self.station = {
            "id": "radio-uuid-1", "name": "Jazz FM", "stream_url": "https://8.8.8.8/jazz.mp3",
            "country": "United States", "tags": "jazz", "codec": "MP3", "bitrate": 128,
        }

    def tearDown(self):
        self.lock_patch.stop()
        self.path_patch.stop()
        self.temp.cleanup()

    def test_search_rejects_short_query(self):
        response = self.client.get("/api/stations/search?q=j")
        self.assertEqual(response.status_code, 400)

    def test_search_returns_directory_stations(self):
        with patch.object(backend.station_directory, "search_directory", return_value=[self.station]) as search:
            response = self.client.get("/api/stations/search?q=jazz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["stations"], [self.station])
        search.assert_called_once_with("jazz")

    def test_search_reports_directory_failure(self):
        with patch.object(backend.station_directory, "search_directory", side_effect=RuntimeError("offline")):
            response = self.client.get("/api/stations/search?q=jazz")
        self.assertEqual(response.status_code, 502)
        self.assertIn("offline", response.get_json()["error"])

    def test_favorites_persist_and_can_be_removed(self):
        with patch.object(backend, "validate_feed_url", return_value=self.station["stream_url"]):
            added = self.client.post("/api/stations/favorites", json=self.station)
        self.assertEqual(added.status_code, 201)
        self.assertEqual(self.client.get("/api/stations/favorites").get_json()["favorites"], [self.station])
        removed = self.client.delete("/api/stations/favorites/radio-uuid-1")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.get_json()["favorites"], [])

    def test_favorite_rejects_private_or_invalid_stream_url(self):
        with patch.object(backend, "validate_feed_url", side_effect=backend.InvalidFeedURL("Feed host must be public")):
            response = self.client.post("/api/stations/favorites", json=self.station)
        self.assertEqual(response.status_code, 400)
        self.assertIn("public", response.get_json()["error"])

    def test_directory_station_playback_validates_and_starts_stream(self):
        mpd = FakeMPD()
        patches = [
            patch.object(backend, "validate_feed_url", return_value=self.station["stream_url"]),
            patch.object(backend, "get_mpd", return_value=mpd),
        ]
        for item in patches:
            item.start()
        try:
            response = self.client.post("/api/stations/play", json=self.station)
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mpd.commands, [("clear",), ("addid", self.station["stream_url"]), ("playid", "12")])

    def test_directory_station_playback_rejects_invalid_stream(self):
        with patch.object(backend, "validate_feed_url", side_effect=backend.InvalidFeedURL("Feed URLs must point to a public host")):
            response = self.client.post("/api/stations/play", json=self.station)
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
