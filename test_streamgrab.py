import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import streamgrab


class FakeYoutubeDL:
    downloaded_urls: list[str] = []

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def extract_info(self, url, download=False):
        if self.options.get("extract_flat"):
            return {
                "title": "Mi lista",
                "entries": [
                    {"id": "song-a", "url": "song-a", "title": "Canción A"},
                    {"id": "song-b", "url": "song-b", "title": "Canción B"},
                ],
            }
        self.downloaded_urls.append(url)
        item_id = url.rsplit("=", 1)[-1]
        self.options["progress_hooks"][0](
            {"status": "finished", "filename": item_id, "info_dict": {"id": item_id}}
        )
        return {"id": item_id, "title": item_id}


class StreamGrabTests(unittest.TestCase):
    def test_application_version_has_a_single_source(self):
        self.assertEqual(streamgrab.APP_VERSION, "1.0")

    def test_url_validation_rejects_credentials_and_external_playlist_entries(self):
        self.assertFalse(streamgrab.is_youtube_url("https://user:secret@youtube.com/watch?v=abc"))
        self.assertIsNone(streamgrab.normalize_playlist_entry_url("https://example.com/video"))
        self.assertEqual(
            streamgrab.normalize_playlist_entry_url("abc_123"),
            "https://www.youtube.com/watch?v=abc_123",
        )

    def test_only_trusted_youtube_media_hosts_are_accepted(self):
        self.assertTrue(streamgrab.is_trusted_thumbnail_url("https://i.ytimg.com/vi/abc/hqdefault.jpg"))
        self.assertFalse(streamgrab.is_trusted_thumbnail_url("https://example.com/image.jpg"))
        self.assertTrue(streamgrab.is_trusted_media_url("https://r1.googlevideo.com/videoplayback?id=abc"))
        self.assertFalse(streamgrab.is_trusted_media_url("https://example.com/video.mp4"))

    def test_history_can_only_manage_streamgrab_media_names(self):
        self.assertTrue(streamgrab.is_managed_download_path("C:/Videos/Tema [abc_123].mp3"))
        self.assertFalse(streamgrab.is_managed_download_path("C:/Users/example/documento.txt"))
        self.assertFalse(streamgrab.is_managed_download_path("C:/Videos/video.mp4"))

    def test_watch_url_is_converted_to_playlist_url(self):
        url = "https://www.youtube.com/watch?v=abc&list=PL123&index=2"
        self.assertEqual(
            streamgrab.canonical_playlist_url(url),
            "https://www.youtube.com/playlist?list=PL123",
        )

    def test_playlist_downloads_every_entry_individually(self):
        FakeYoutubeDL.downloaded_urls = []
        app = object.__new__(streamgrab.DownloaderApp)
        app.cancel_event = threading.Event()
        app.downloaded_entry_ids = set()
        app.events = queue.Queue()
        app._base_options = lambda *_args, **_kwargs: {}
        app._find_downloaded_file = lambda *_args: Path("C:/fake/song.mp3")
        app._queue_downloaded_item = lambda *_args: True

        with tempfile.TemporaryDirectory() as destination, patch.object(
            streamgrab, "YoutubeDL", FakeYoutubeDL
        ):
            app._download_worker(
                "https://www.youtube.com/watch?v=abc&list=PL123",
                destination,
                "Audio MP3",
                "Mejor disponible",
                True,
            )

        self.assertEqual(
            FakeYoutubeDL.downloaded_urls,
            [
                "https://www.youtube.com/watch?v=song-a",
                "https://www.youtube.com/watch?v=song-b",
            ],
        )
        events = []
        while not app.events.empty():
            events.append(app.events.get())
        done = next(payload for event, payload in events if event == "done")
        self.assertEqual(done["item_count"], 2)
        self.assertEqual(done["skipped_count"], 0)

    def test_edge_session_is_only_added_when_requested(self):
        app = object.__new__(streamgrab.DownloaderApp)
        public_options = app._base_options(False)
        private_options = app._base_options(True)

        self.assertNotIn("cookiesfrombrowser", public_options)
        self.assertEqual(private_options["cookiesfrombrowser"], ("edge",))

    def test_private_playlist_error_explains_edge_access(self):
        message = streamgrab.friendly_youtube_error(
            "ERROR: YouTube said: The playlist does not exist.",
            playlist=True,
            use_edge_session=False,
        )

        self.assertIn("Acceso privado (Edge)", message)

    def test_downloaded_audio_is_found_for_history(self):
        app = object.__new__(streamgrab.DownloaderApp)
        with tempfile.TemporaryDirectory() as destination:
            expected = Path(destination) / "001 - Canción [abc123].mp3"
            expected.touch()
            found = app._find_downloaded_file(
                Path(destination),
                {"id": "abc123", "title": "Canción"},
                "Audio MP3",
            )
        self.assertEqual(found, expected)


if __name__ == "__main__":
    unittest.main()
