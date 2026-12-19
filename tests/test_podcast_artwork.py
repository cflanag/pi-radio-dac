import json
from email.message import Message
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

from backend import app as backend


SUBSCRIPTION_ID = "68869298-d5a6-4236-b7bf-25c2238c2bbe"
ARTWORK = "https://8.8.8.8/podcast-cover.jpg"


class ArtworkResponse:
    def __init__(self, body=b"\xff\xd8\xffimage bytes", content_type="image/jpeg", content_length=True):
        self.body = body
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        if content_length:
            self.headers["Content-Length"] = str(len(body))
        self.read_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, size=-1):
        self.read_sizes.append(size)
        return self.body[:size]


class PodcastArtworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.subscriptions_file = Path(self.temp.name) / "subscriptions.json"
        self.subscriptions_file.write_text(json.dumps([
            {"id": SUBSCRIPTION_ID, "title": "The Daily", "feed_url": "https://feed.example/rss"}
        ]), encoding="utf-8")
        self.patch = patch.object(backend, "SUBSCRIPTIONS_FILE", self.subscriptions_file)
        self.patch.start()
        self.client = backend.app.test_client()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_extracts_itunes_and_feed_image_fields(self):
        itunes_feed = SimpleNamespace(feed={"itunes_image": {"href": ARTWORK}})
        rss_feed = SimpleNamespace(feed={"image": {"href": ARTWORK}})
        atom_feed = SimpleNamespace(feed={"image": {"url": ARTWORK}})

        self.assertEqual(backend.podcast_artwork_url(itunes_feed), ARTWORK)
        self.assertEqual(backend.podcast_artwork_url(rss_feed), ARTWORK)
        self.assertEqual(backend.podcast_artwork_url(atom_feed), ARTWORK)

    def test_extracts_atom_logo_and_icon(self):
        logo_feed = SimpleNamespace(feed={"logo": ARTWORK})
        icon_feed = SimpleNamespace(feed={"icon": ARTWORK})

        self.assertEqual(backend.podcast_artwork_url(logo_feed), ARTWORK)
        self.assertEqual(backend.podcast_artwork_url(icon_feed), ARTWORK)

    def test_resolves_relative_artwork_against_effective_feed_url(self):
        feed = SimpleNamespace(
            href="https://8.8.8.8/redirected/feeds/daily.xml",
            feed={"logo": "../images/cover.jpg"},
        )

        self.assertEqual(
            backend.podcast_artwork_url(feed, "https://8.8.8.8/original/feed.xml"),
            "https://8.8.8.8/redirected/images/cover.jpg",
        )

    def test_rejects_private_and_malformed_artwork_urls(self):
        for url in ("http://127.0.0.1/cover.jpg", "file:///etc/passwd", "https://user:pass@8.8.8.8/image"):
            with self.subTest(url=url):
                feed = SimpleNamespace(feed={"itunes_image": {"href": url}})
                self.assertIsNone(backend.podcast_artwork_url(feed))

    def test_refresh_persists_artwork_for_existing_legacy_subscription(self):
        feed = SimpleNamespace(
            feed={"itunes_image": {"href": ARTWORK}},
            entries=[{"id": "episode-1", "title": "Episode"}],
        )
        with patch.object(backend, "fetch_feed", return_value=feed):
            response = self.client.post("/api/podcasts/subscriptions/refresh")

        self.assertEqual(response.status_code, 200)
        saved = json.loads(self.subscriptions_file.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["artwork_url"], ARTWORK)
        self.assertEqual(saved[0]["title"], "The Daily")
        self.assertEqual(saved[0]["feed_url"], "https://feed.example/rss")

    def test_subscription_creation_saves_feed_artwork(self):
        self.subscriptions_file.write_text("[]", encoding="utf-8")
        parsed_feed = SimpleNamespace(
            feed={"title": "New podcast", "image": {"href": ARTWORK}},
            entries=[],
        )
        with patch.object(backend, "fetch_feed", return_value=parsed_feed):
            response = self.client.post(
                "/api/podcasts/subscriptions",
                json={"feed_url": "https://8.8.8.8/feed.xml"},
            )

        self.assertEqual(response.status_code, 201)
        saved = json.loads(self.subscriptions_file.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["artwork_url"], ARTWORK)

    def test_missing_artwork_returns_404(self):
        response = self.client.get(f"/api/podcasts/subscriptions/{SUBSCRIPTION_ID}/artwork")
        self.assertEqual(response.status_code, 404)

    def test_malformed_subscription_structure_returns_json_500(self):
        for malformed_json in ("{}", "[null]"):
            with self.subTest(malformed_json=malformed_json):
                self.subscriptions_file.write_text(malformed_json, encoding="utf-8")
                response = self.client.get(f"/api/podcasts/subscriptions/{SUBSCRIPTION_ID}/artwork")

                self.assertEqual(response.status_code, 500)
                self.assertIn("Could not read subscriptions", response.get_json()["error"])

    def test_endpoint_returns_bounded_image_with_upstream_content_type(self):
        subscriptions = json.loads(self.subscriptions_file.read_text(encoding="utf-8"))
        subscriptions[0]["artwork_url"] = ARTWORK
        self.subscriptions_file.write_text(json.dumps(subscriptions), encoding="utf-8")
        payload = b"\xff\xd8\xffjpeg bytes"
        with patch.object(backend, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = ArtworkResponse(payload)
            response = self.client.get(f"/api/podcasts/subscriptions/{SUBSCRIPTION_ID}/artwork")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, payload)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=3600")

    def test_rejects_oversized_artwork_without_content_length_with_bounded_read(self):
        response_body = b"\xff\xd8\xff" + b"x" * backend.MAX_ARTWORK_BYTES
        upstream = ArtworkResponse(response_body, content_length=False)
        with patch.object(backend, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = upstream
            with self.assertRaises(backend.FeedFetchError):
                backend.fetch_artwork(ARTWORK)

        self.assertEqual(upstream.read_sizes, [backend.MAX_ARTWORK_BYTES + 1])

    def test_rejects_oversized_declared_artwork_before_reading(self):
        upstream = ArtworkResponse(b"\xff\xd8\xff", content_length=False)
        upstream.headers["Content-Length"] = str(backend.MAX_ARTWORK_BYTES + 1)
        with patch.object(backend, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = upstream
            with self.assertRaises(backend.FeedFetchError):
                backend.fetch_artwork(ARTWORK)

        self.assertEqual(upstream.read_sizes, [])

    def test_rejects_unsupported_and_spoofed_image_content_types(self):
        for body, content_type in (
            (b"not an image", "application/octet-stream"),
            (b"not a jpeg", "image/jpeg"),
        ):
            with self.subTest(content_type=content_type):
                with patch.object(backend, "build_opener") as build_opener:
                    build_opener.return_value.open.return_value = ArtworkResponse(body, content_type)
                    with self.assertRaises(backend.FeedFetchError):
                        backend.fetch_artwork(ARTWORK)

    def test_upstream_artwork_failure_returns_502(self):
        subscriptions = json.loads(self.subscriptions_file.read_text(encoding="utf-8"))
        subscriptions[0]["artwork_url"] = ARTWORK
        self.subscriptions_file.write_text(json.dumps(subscriptions), encoding="utf-8")
        with patch.object(backend, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = URLError("upstream unavailable")
            response = self.client.get(f"/api/podcasts/subscriptions/{SUBSCRIPTION_ID}/artwork")

        self.assertEqual(response.status_code, 502)
        self.assertIn("Could not retrieve artwork", response.get_json()["error"])

    def test_endpoint_does_not_fetch_saved_private_artwork_url(self):
        subscriptions = json.loads(self.subscriptions_file.read_text(encoding="utf-8"))
        subscriptions[0]["artwork_url"] = "http://127.0.0.1/secret"
        self.subscriptions_file.write_text(json.dumps(subscriptions), encoding="utf-8")
        with patch.object(backend, "build_opener", side_effect=AssertionError("network request made")):
            response = self.client.get(f"/api/podcasts/subscriptions/{SUBSCRIPTION_ID}/artwork")
        self.assertEqual(response.status_code, 404)

    def test_safe_redirect_handler_rejects_private_redirect_target(self):
        handler = backend.SafeRedirectHandler()
        request = backend.Request("https://8.8.8.8/cover.jpg")
        with self.assertRaises(backend.FeedFetchError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://127.0.0.1/private")


if __name__ == "__main__":
    unittest.main()
