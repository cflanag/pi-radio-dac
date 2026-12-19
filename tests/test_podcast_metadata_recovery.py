import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from backend import app as backend


DAILY_ID = "68869298-d5a6-4236-b7bf-25c2238c2bbe"
OTHER_ID = "11111111-2222-4333-8444-555555555555"
MATCHES = {
    "3b863872-4314-440d-84e3-66fd7ad11771": "The Killing of Jacky Liang and the Reckoning It Provoked",
    "4e856635-d259-4c93-8416-2a337d9918cc": "A New, Fragile Coalition Takes Power in Israel",
    "7cf9e5f0-c10d-4707-82c7-eb82d640ffd8": "How a 1,000-Year-Old Tapestry Took London by Storm",
}
UNMATCHED_ID = "b9f762bd-2284-4ea7-9927-b685e0a36e78"


class PodcastMetadataRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.music = self.root / "music"
        self.music.mkdir()
        self.subscriptions = self.root / "subscriptions.json"
        self.metadata = self.root / "downloads.json"
        self.subscription_data = [
            {"id": DAILY_ID, "title": "The Daily", "feed_url": "https://daily.example/feed"},
            {"id": OTHER_ID, "title": "Other Cast", "feed_url": "https://other.example/feed"},
        ]
        self.subscriptions.write_text(json.dumps(self.subscription_data), encoding="utf-8")
        self.metadata.write_text("{}", encoding="utf-8")
        self.patches = [
            patch.object(backend, "PODCAST_MUSIC_DIR", self.music),
            patch.object(backend, "SUBSCRIPTIONS_FILE", self.subscriptions),
            patch.object(backend, "DOWNLOADS_METADATA_FILE", self.metadata),
        ]
        for item in self.patches:
            item.start()
        self.client = backend.app.test_client()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def add_file(self, subscription_id, episode_id):
        path = self.music / subscription_id / (episode_id + ".mp3")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture audio")
        return path

    def daily_feed(self, fail_other=False):
        entries = [{"id": episode_id, "title": title} for episode_id, title in MATCHES.items()]
        entries.extend([
            {"guid": "guid-only", "title": "Matched through GUID"},
            {"id": "duplicate-id", "title": "First duplicate"},
            {"id": "duplicate-id", "title": "Second duplicate"},
        ])

        def fetch(url):
            if "other.example" in url:
                if fail_other:
                    raise backend.FeedFetchError("temporary failure")
                return SimpleNamespace(entries=[])
            return SimpleNamespace(entries=entries)

        return fetch

    def test_exact_matches_duplicate_ids_unknown_id_and_idempotency(self):
        for episode_id in list(MATCHES) + [UNMATCHED_ID, "duplicate-id", "guid-only"]:
            self.add_file(DAILY_ID, episode_id)
        with patch.object(backend, "fetch_feed", side_effect=self.daily_feed()):
            first = self.client.post("/api/podcasts/downloads/recover").get_json()
            second = self.client.post("/api/podcasts/downloads/recover").get_json()

        records = json.loads(self.metadata.read_text(encoding="utf-8"))
        self.assertEqual(first["recovered"], 4)
        self.assertEqual(first["unmatched"], 2)
        self.assertEqual(first["feed_errors"], 0)
        self.assertEqual(second["recovered"], 0)
        self.assertEqual(second["unmatched"], 2)
        self.assertEqual(len(records), 4)
        self.assertEqual({record["title"] for record in records.values()}, set(MATCHES.values()) | {"Matched through GUID"})
        self.assertTrue(all(record["podcast_name"] == "The Daily" for record in records.values()))

    def test_bad_paths_are_skipped_and_feed_error_isolated(self):
        self.add_file(DAILY_ID, next(iter(MATCHES)))
        self.add_file(OTHER_ID, "not-in-feed")
        self.add_file("not-a-uuid", "broken")
        nested = self.music / DAILY_ID / "nested"
        nested.mkdir(parents=True)
        (nested / "bad.mp3").write_bytes(b"fixture")
        with patch.object(backend, "fetch_feed", side_effect=self.daily_feed(fail_other=True)):
            result = self.client.post("/api/podcasts/downloads/recover").get_json()

        records = json.loads(self.metadata.read_text(encoding="utf-8"))
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["unmatched"], 1)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["feed_errors"], 1)
        self.assertEqual(len(records), 1)

    def test_existing_known_fields_and_extra_fields_are_preserved(self):
        episode_id = next(iter(MATCHES))
        path = self.add_file(DAILY_ID, episode_id)
        relative = "podcasts/" + path.relative_to(self.music).as_posix()
        download_id = backend.download_id_for_path(relative)
        existing = {
            "title": "Manually curated title",
            "podcast_name": "",
            "custom_note": "keep me",
        }
        self.metadata.write_text(json.dumps({download_id: existing}), encoding="utf-8")
        with patch.object(backend, "fetch_feed", side_effect=self.daily_feed()):
            result = self.client.post("/api/podcasts/downloads/recover").get_json()

        saved = json.loads(self.metadata.read_text(encoding="utf-8"))[download_id]
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(saved["title"], "Manually curated title")
        self.assertEqual(saved["podcast_name"], "The Daily")
        self.assertEqual(saved["custom_note"], "keep me")

    def test_complete_metadata_with_id_absent_from_feed_is_not_unmatched(self):
        path = self.add_file(DAILY_ID, UNMATCHED_ID)
        relative = "podcasts/" + path.relative_to(self.music).as_posix()
        download_id = backend.download_id_for_path(relative)
        existing = {
            "title": "Previously recovered title",
            "podcast_name": "The Daily",
            "episode_id": UNMATCHED_ID,
            "subscription_id": DAILY_ID,
            "relative_path": relative,
            "file_size": path.stat().st_size,
            "download_date": "2025-01-01T00:00:00+00:00",
            "custom_note": "preserve this",
        }
        original_json = {download_id: existing}
        self.metadata.write_text(json.dumps(original_json), encoding="utf-8")
        fetch = self.daily_feed()
        with patch.object(backend, "fetch_feed", side_effect=fetch) as mocked_fetch:
            result = self.client.post("/api/podcasts/downloads/recover").get_json()

        saved = json.loads(self.metadata.read_text(encoding="utf-8"))
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["unmatched"], 0)
        self.assertEqual(result["feed_errors"], 0)
        self.assertEqual(saved, original_json)
        mocked_fetch.assert_not_called()

    def test_missing_episode_id_is_filled_without_replacing_known_names(self):
        episode_id = next(iter(MATCHES))
        path = self.add_file(DAILY_ID, episode_id)
        relative = "podcasts/" + path.relative_to(self.music).as_posix()
        download_id = backend.download_id_for_path(relative)
        existing = {
            "title": "Manually curated title",
            "podcast_name": "Curated podcast",
            "subscription_id": DAILY_ID,
            "relative_path": relative,
            "file_size": path.stat().st_size,
            "download_date": "2025-01-01T00:00:00+00:00",
            "custom_note": "preserve this",
        }
        self.metadata.write_text(json.dumps({download_id: existing}), encoding="utf-8")
        with patch.object(backend, "fetch_feed", side_effect=self.daily_feed()):
            result = self.client.post("/api/podcasts/downloads/recover").get_json()

        saved = json.loads(self.metadata.read_text(encoding="utf-8"))[download_id]
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["unmatched"], 0)
        self.assertEqual(saved["episode_id"], episode_id)
        self.assertEqual(saved["title"], "Manually curated title")
        self.assertEqual(saved["podcast_name"], "Curated podcast")
        self.assertEqual(saved["custom_note"], "preserve this")

    def test_invalid_file_size_and_download_date_are_repaired(self):
        episode_id = next(iter(MATCHES))
        path = self.add_file(DAILY_ID, episode_id)
        relative = "podcasts/" + path.relative_to(self.music).as_posix()
        download_id = backend.download_id_for_path(relative)
        existing = {
            "title": "Manually curated title",
            "podcast_name": "Curated podcast",
            "episode_id": episode_id,
            "subscription_id": DAILY_ID,
            "relative_path": relative,
            "file_size": "unknown",
            "download_date": "not-a-date",
            "custom_note": "preserve this",
        }
        self.metadata.write_text(json.dumps({download_id: existing}), encoding="utf-8")
        with patch.object(backend, "fetch_feed", side_effect=self.daily_feed()):
            result = self.client.post("/api/podcasts/downloads/recover").get_json()

        saved = json.loads(self.metadata.read_text(encoding="utf-8"))[download_id]
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(saved["file_size"], path.stat().st_size)
        self.assertNotEqual(saved["download_date"], "not-a-date")
        self.assertIsNotNone(backend.datetime.fromisoformat(saved["download_date"]))
        self.assertEqual(saved["title"], "Manually curated title")
        self.assertEqual(saved["podcast_name"], "Curated podcast")
        self.assertEqual(saved["custom_note"], "preserve this")


if __name__ == "__main__":
    unittest.main()
