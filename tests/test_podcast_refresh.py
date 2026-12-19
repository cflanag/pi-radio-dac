import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import app as backend


SUBSCRIPTIONS = [
    {"id": "68869298-d5a6-4236-b7bf-25c2238c2bbe", "title": "The Daily", "feed_url": "https://daily.example/feed"},
    {"id": "11111111-2222-4333-8444-555555555555", "title": "Other Cast", "feed_url": "https://other.example/feed"},
]


class PodcastRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.subscriptions_file = self.root / "subscriptions.json"
        self.refresh_state_file = self.root / "refresh-state.json"
        self.subscriptions_file.write_text(json.dumps(SUBSCRIPTIONS), encoding="utf-8")
        self.patches = [
            patch.object(backend, "SUBSCRIPTIONS_FILE", self.subscriptions_file),
            patch.object(backend, "PODCAST_REFRESH_STATE_FILE", self.refresh_state_file),
        ]
        for item in self.patches:
            item.start()
        self.client = backend.app.test_client()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    @staticmethod
    def feed(entries):
        return SimpleNamespace(entries=entries)

    def test_fetches_each_subscription_once_and_deduplicates_by_id_and_guid(self):
        daily_entries = [
            {"id": "episode-1"},
            {"id": "episode-1", "guid": "episode-1", "title": "First valid title",
             "enclosures": [{"href": "https://audio.example/one.mp3", "type": "audio/mpeg"}]},
            {"id": "episode-1", "title": "Duplicate title"},
            {"guid": "guid-only", "title": "GUID episode"},
        ]
        other_entries = [{"id": "other-1", "title": "Other episode"}]
        with patch.object(backend, "fetch_feed", side_effect=[self.feed(daily_entries), self.feed(other_entries)]) as fetch:
            with patch.object(backend, "download_episode", side_effect=AssertionError("audio download called")) as download, \
                    patch.object(backend, "build_opener", side_effect=AssertionError("network opener used")) as opener:
                response = self.client.post("/api/podcasts/subscriptions/refresh")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["refreshed"], 2)
        self.assertEqual(data["feed_errors"], 0)
        self.assertEqual(fetch.call_count, 2)
        fetch.assert_any_call(SUBSCRIPTIONS[0]["feed_url"])
        fetch.assert_any_call(SUBSCRIPTIONS[1]["feed_url"])
        download.assert_not_called()
        opener.assert_not_called()
        results = {item["subscription_id"]: item for item in data["results"]}
        daily = results[SUBSCRIPTIONS[0]["id"]]["episodes"]
        self.assertEqual([episode["title"] for episode in daily], ["First valid title", "GUID episode"])
        self.assertEqual(daily[0]["audio_url"], "https://audio.example/one.mp3")
        self.assertTrue(results[SUBSCRIPTIONS[0]["id"]]["last_successful_refresh"])

    def test_feed_failure_does_not_block_success_and_keeps_failed_timestamp(self):
        old_timestamp = "2025-01-01T00:00:00+00:00"
        self.refresh_state_file.write_text(json.dumps({SUBSCRIPTIONS[1]["id"]: old_timestamp}), encoding="utf-8")
        with patch.object(backend, "fetch_feed", side_effect=[
            self.feed([{"id": "fresh", "title": "Fresh episode"}]),
            backend.FeedFetchError("feed unavailable"),
        ]) as fetch:
            response = self.client.post("/api/podcasts/subscriptions/refresh")

        data = response.get_json()
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(data["refreshed"], 1)
        self.assertEqual(data["feed_errors"], 1)
        results = {item["subscription_id"]: item for item in data["results"]}
        self.assertEqual(results[SUBSCRIPTIONS[0]["id"]]["episodes"][0]["title"], "Fresh episode")
        self.assertIsNone(results[SUBSCRIPTIONS[0]["id"]]["error"])
        self.assertIn("feed unavailable", results[SUBSCRIPTIONS[1]["id"]]["error"])
        self.assertEqual(results[SUBSCRIPTIONS[1]["id"]]["last_successful_refresh"], old_timestamp)
        saved = json.loads(self.refresh_state_file.read_text(encoding="utf-8"))
        self.assertTrue(saved[SUBSCRIPTIONS[0]["id"]])
        self.assertEqual(saved[SUBSCRIPTIONS[1]["id"]], old_timestamp)

    def test_invalid_feeds_are_reported_independently(self):
        with patch.object(backend, "fetch_feed", side_effect=[
            backend.InvalidFeedURL("invalid URL"),
            backend.FeedFetchError("network error"),
        ]) as fetch:
            response = self.client.post("/api/podcasts/subscriptions/refresh")

        data = response.get_json()
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(data["refreshed"], 0)
        self.assertEqual(data["feed_errors"], 2)
        self.assertTrue(all(result["error"] for result in data["results"]))
        self.assertFalse(self.refresh_state_file.exists())

    def test_empty_subscriptions_returns_empty_results_without_fetching(self):
        self.subscriptions_file.write_text("[]", encoding="utf-8")
        with patch.object(backend, "fetch_feed") as fetch:
            response = self.client.post("/api/podcasts/subscriptions/refresh")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"results": [], "refreshed": 0, "feed_errors": 0})
        fetch.assert_not_called()
        self.assertFalse(self.refresh_state_file.exists())

    def test_timestamp_persists_updates_on_repeat_refresh_and_is_returned_by_subscriptions_api(self):
        entries = [{"id": "episode-1", "title": "Episode"}]
        class ControlledDateTime:
            values = iter((
                datetime(2025, 1, 1, tzinfo=timezone.utc),
                datetime(2025, 1, 2, tzinfo=timezone.utc),
                datetime(2025, 1, 3, tzinfo=timezone.utc),
                datetime(2025, 1, 4, tzinfo=timezone.utc),
            ))

            @classmethod
            def now(cls, tz=None):
                return next(cls.values)

        with patch.object(backend, "datetime", ControlledDateTime), patch.object(
            backend, "fetch_feed", side_effect=[self.feed(entries) for _ in range(4)]
        ) as fetch:
            first = self.client.post("/api/podcasts/subscriptions/refresh").get_json()
            first_timestamp = first["results"][0]["last_successful_refresh"]
            second = self.client.post("/api/podcasts/subscriptions/refresh").get_json()

        self.assertEqual(fetch.call_count, 4)
        second_timestamp = second["results"][0]["last_successful_refresh"]
        self.assertNotEqual(first_timestamp, second_timestamp)
        saved = json.loads(self.refresh_state_file.read_text(encoding="utf-8"))
        self.assertEqual(saved[SUBSCRIPTIONS[0]["id"]], second_timestamp)
        subscriptions = self.client.get("/api/podcasts/subscriptions").get_json()["subscriptions"]
        self.assertEqual(subscriptions[0]["last_successful_refresh"], second_timestamp)


if __name__ == "__main__":
    unittest.main()
