import multiprocessing
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import app as backend


def hold_process_lock(lock_path, active, maximum, barrier):
    backend.MPD_QUEUE_LOCK_FILE = Path(lock_path)
    barrier.wait(timeout=3)
    with backend.mpd_queue_lock():
        with active.get_lock():
            active.value += 1
        with maximum.get_lock():
            maximum.value = max(maximum.value, active.value)
        time.sleep(0.1)
        with active.get_lock():
            active.value -= 1


class FakeMPD:
    def __init__(self, volume=37):
        self.volume = volume
        self.queue = []
        self.current = {}
        self.commands = []
        self.next_id = 1

    def clear(self):
        self.commands.append(("clear",))
        self.queue.clear()
        self.current = {}

    def addid(self, path):
        self.commands.append(("addid", path))
        song_id = str(self.next_id)
        self.next_id += 1
        self.queue.append({"id": song_id, "file": path})
        return song_id

    def playid(self, song_id):
        self.commands.append(("playid", song_id))
        self.current = next(song.copy() for song in self.queue if song["id"] == song_id)

    def find(self, _field, path):
        return [{"file": path}]

    def update(self, _path):
        self.commands.append(("update", _path))

    def status(self):
        return {"state": "play" if self.current else "stop", "volume": str(self.volume)}

    def currentsong(self):
        return self.current.copy()

    def close(self):
        pass

    def disconnect(self):
        pass


class StationPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lock_path = Path(self.temp.name) / "mpd-queue.lock"
        self.lock_patch = patch.object(backend, "MPD_QUEUE_LOCK_FILE", self.lock_path)
        self.lock_patch.start()
        self.mpd = FakeMPD()
        self.mpd_patch = patch.object(backend, "get_mpd", return_value=self.mpd)
        self.mpd_patch.start()
        self.client = backend.app.test_client()

    def tearDown(self):
        self.mpd_patch.stop()
        self.lock_patch.stop()
        self.temp.cleanup()

    def test_selects_fip_from_backend_allowlist(self):
        response = self.client.post("/api/stations/fip/play")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["station"], {"id": "fip", "name": "FIP"})
        self.assertEqual(self.mpd.commands, [
            ("clear",),
            ("addid", backend.RADIO_STATIONS["fip"]["stream_url"]),
            ("playid", "1"),
        ])

    def test_selects_wwoz_from_backend_allowlist(self):
        response = self.client.post("/api/stations/wwoz/play")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["station"], {"id": "wwoz", "name": "WWOZ"})
        self.assertEqual(self.mpd.queue[0]["file"], backend.RADIO_STATIONS["wwoz"]["stream_url"])

    def test_rejects_unknown_station_without_connecting_to_mpd(self):
        with patch.object(backend, "get_mpd", side_effect=AssertionError("MPD must not be touched")):
            response = self.client.post("/api/stations/arbitrary/play")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "Unknown station")

    def test_status_reports_selected_allowlisted_station(self):
        self.mpd.current = {"file": backend.RADIO_STATIONS["fip"]["stream_url"]}

        response = self.client.get("/api/status")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["station"], {"id": "fip", "name": "FIP"})

    def test_station_change_does_not_modify_mpd_volume(self):
        original_volume = self.mpd.volume

        self.assertEqual(self.client.post("/api/stations/wwoz/play").status_code, 200)
        status = self.client.get("/api/status").get_json()

        self.assertEqual(int(status["status"]["volume"]), original_volume)
        self.assertFalse(any(command[0] == "setvol" for command in self.mpd.commands))

    def test_downloaded_podcast_playback_still_adds_and_starts_episode(self):
        item = {"relative_path": "podcasts/subscription/episode.mp3"}
        with patch.object(backend, "resolve_download", return_value=(item, Path(self.temp.name) / "episode.mp3")):
            response = self.client.post("/api/podcasts/downloads/download-id/play")

        self.assertEqual(response.status_code, 200)
        self.assertIn(("addid", item["relative_path"]), self.mpd.commands)
        self.assertIn(("playid", "1"), self.mpd.commands)
        self.assertEqual(self.mpd.current["file"], item["relative_path"])

    def test_subscribed_podcast_playback_still_downloads_and_starts_episode(self):
        subscription_id = "68869298-d5a6-4236-b7bf-25c2238c2bbe"
        playback_path = "podcasts/subscription/episode.mp3"
        music_root = Path(self.temp.name) / "music"
        destination = music_root / "subscription" / "episode.mp3"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"podcast audio")
        feed = SimpleNamespace(entries=[{
            "id": "episode-1",
            "title": "Podcast episode title",
            "links": [{
                "rel": "enclosure",
                "href": "https://8.8.8.8/episode.mp3",
                "type": "audio/mpeg",
            }],
        }])
        patches = [
            patch.object(backend, "get_subscription", return_value={
                "id": subscription_id,
                "title": "Test podcast",
                "feed_url": "https://8.8.8.8/feed.xml",
            }),
            patch.object(backend, "fetch_feed", return_value=feed),
            patch.object(backend, "download_episode", return_value=(playback_path, True)),
            patch.object(backend, "PODCAST_MUSIC_DIR", music_root),
            patch.object(backend, "DOWNLOADS_METADATA_FILE", Path(self.temp.name) / "downloads.json"),
        ]
        for item in patches:
            item.start()
        try:
            response = self.client.post(
                f"/api/podcasts/subscriptions/{subscription_id}/play",
                json={"episode_id": "episode-1"},
            )
        finally:
            for item in reversed(patches):
                item.stop()

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["episode"]["title"], "Podcast episode title")
        self.assertIn(("addid", playback_path), self.mpd.commands)
        self.assertIn(("playid", "1"), self.mpd.commands)
        self.assertEqual(self.mpd.current["file"], playback_path)

    def test_station_selection_reports_mpd_errors(self):
        self.mpd.playid = lambda _song_id: (_ for _ in ()).throw(RuntimeError("MPD unavailable"))

        response = self.client.post("/api/stations/fip/play")

        self.assertEqual(response.status_code, 502)
        self.assertIn("MPD unavailable", response.get_json()["error"])

    def test_queue_lock_serializes_independent_processes(self):
        context = multiprocessing.get_context("fork")
        active = context.Value("i", 0)
        maximum = context.Value("i", 0)
        barrier = context.Barrier(2)
        processes = [
            context.Process(
                target=hold_process_lock,
                args=(str(self.lock_path), active, maximum, barrier),
            )
            for _ in range(2)
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=5)

        self.assertTrue(all(not process.is_alive() for process in processes))
        self.assertTrue(all(process.exitcode == 0 for process in processes))
        self.assertEqual(maximum.value, 1)


if __name__ == "__main__":
    unittest.main()
