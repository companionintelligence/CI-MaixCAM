"""
Tests for the CI-Server upload transport

Covers the pure CaptureEvent mapping and the URL-fallback/retry logic with
requests.post mocked out - no real network call, no maix import, matching
the off-device-testable scope the rest of tests/ holds to.

Run with:  python3 -m unittest discover tests
"""

import os
import sys
import json
import gzip
import tempfile
import shutil
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from utils.config import Config  # noqa: E402
from network.uploader import NetworkUploader, build_capture_event  # noqa: E402


class FakeResponse:
    def __init__(self, status_code, text="", json_data=None):
        self.status_code = status_code
        self.text = text
        self.ok = 200 <= status_code < 400
        self.json_data = json_data

    def json(self):
        if self.json_data is None:
            raise ValueError("no JSON body")
        return self.json_data


class TestBuildCaptureEvent(unittest.TestCase):
    """The pure event -> CI-Server CaptureEvent mapping"""

    def test_maps_the_common_fields(self):
        event = {
            "event_id": "evt-1",
            "timestamp": "2026-09-27T12:00:00+00:00",
            "type": "object_detection",
            "model": "Object Classification",
            "confidence_scores": [0.7, 0.91],
            "data": {"objects": [{"class": "person"}]},
        }

        capture_event = build_capture_event(event, device_id="abc123")

        self.assertEqual(capture_event["source_type"], "capture")
        self.assertEqual(capture_event["source_system"], "ci-maixcam")
        self.assertEqual(capture_event["source_id"], "ci-maixcam:abc123:evt-1")
        self.assertEqual(capture_event["kind"], "object_detection")
        self.assertEqual(capture_event["occurred_at"], "2026-09-27T12:00:00+00:00")
        self.assertEqual(capture_event["observed_at"], "2026-09-27T12:00:00+00:00")
        self.assertEqual(capture_event["title"], "Object Classification")
        self.assertEqual(capture_event["confidence_score"], 0.91)
        self.assertEqual(capture_event["payload"]["device_id"], "abc123")
        self.assertEqual(capture_event["payload"]["objects"], [{"class": "person"}])

    def test_omits_title_when_no_model(self):
        event = {"event_id": "evt-2", "timestamp": "2026-09-27T12:00:00+00:00", "type": "ocr_detection"}
        capture_event = build_capture_event(event, device_id="abc123")
        self.assertNotIn("title", capture_event)

    def test_omits_confidence_score_when_no_scores(self):
        event = {"event_id": "evt-3", "timestamp": "2026-09-27T12:00:00+00:00", "type": "audio_event"}
        capture_event = build_capture_event(event, device_id="abc123")
        self.assertNotIn("confidence_score", capture_event)

    def test_falls_back_to_occurred_at_when_event_id_is_missing(self):
        event = {"timestamp": "2026-09-27T12:00:00+00:00", "type": "object_detection"}
        capture_event = build_capture_event(event, device_id="abc123")
        self.assertEqual(capture_event["source_id"], "ci-maixcam:abc123:2026-09-27T12:00:00+00:00")


class UploaderTestCase(unittest.TestCase):
    """Common uploader-pointed-at-a-fake-server plumbing"""

    def setUp(self):
        self.config_dir = tempfile.mkdtemp()
        config_path = os.path.join(self.config_dir, 'companion_config.json')
        self.config = Config(config_path=config_path)
        self.storage_dir = os.path.join(self.config_dir, 'logs')
        os.makedirs(self.storage_dir)
        self.config.set("storage.base_path", self.storage_dir)
        self.config.set("network.endpoint_url", "https://ci-server.example")
        self.config.set("network.api_key", "test-api-key")
        self.config.set("network.retry_attempts", 1)
        self.config.set("network.retry_delay_seconds", 0)
        self.uploader = NetworkUploader(self.config)

    def tearDown(self):
        shutil.rmtree(self.config_dir, ignore_errors=True)


class TestPostWithFallback(UploaderTestCase):

    @patch("network.uploader.requests.post")
    def test_succeeds_on_the_bare_path(self, mock_post):
        mock_post.return_value = FakeResponse(200)

        self.assertTrue(self.uploader._post_with_fallback(("/v1/events", "/api/v1/events"), {}))
        mock_post.assert_called_once()
        self.assertEqual(mock_post.call_args.args[0], "https://ci-server.example/v1/events")
        self.assertEqual(mock_post.call_args.kwargs["headers"]["x-api-key"], "test-api-key")

    @patch("network.uploader.requests.post")
    def test_falls_back_to_the_api_prefixed_path_on_404(self, mock_post):
        mock_post.side_effect = [FakeResponse(404), FakeResponse(200)]

        self.assertTrue(self.uploader._post_with_fallback(("/v1/events", "/api/v1/events"), {}))
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_post.call_args.args[0], "https://ci-server.example/api/v1/events")

    @patch("network.uploader.requests.post")
    def test_fails_when_every_path_404s(self, mock_post):
        mock_post.side_effect = [FakeResponse(404), FakeResponse(404)]
        self.assertFalse(self.uploader._post_with_fallback(("/v1/events", "/api/v1/events"), {}))

    @patch("network.uploader.requests.post")
    def test_a_real_error_status_does_not_try_the_fallback_path(self, mock_post):
        mock_post.return_value = FakeResponse(401, "unauthorized")

        self.assertFalse(self.uploader._post_with_fallback(("/v1/events", "/api/v1/events"), {}))
        mock_post.assert_called_once()

    @patch("network.uploader.requests.post")
    def test_a_connection_error_does_not_try_the_fallback_path(self, mock_post):
        import requests
        mock_post.side_effect = requests.exceptions.ConnectionError("no route to host")

        self.assertFalse(self.uploader._post_with_fallback(("/v1/events", "/api/v1/events"), {}))
        mock_post.assert_called_once()


class TestUploadSingleFile(UploaderTestCase):

    def _write_session(self, events):
        session_file = os.path.join(self.storage_dir, "session_test.json")
        with open(session_file, "w") as f:
            json.dump({"session_id": "s1", "events": events}, f)
        return session_file

    @patch("network.uploader.requests.post")
    def test_uploads_events_then_nudges_finish(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "model": "Object Classification", "data": {}},
        ])
        mock_post.return_value = FakeResponse(
            200, json_data={"ingested": 1, "duplicate": 0, "rejected": []}
        )

        self.assertTrue(self.uploader._upload_single_file(session_file))

        called_urls = [call.args[0] for call in mock_post.call_args_list]
        self.assertIn("https://ci-server.example/v1/events", called_urls)
        self.assertIn("https://ci-server.example/v1/ingest/finish", called_urls)

    @patch("network.uploader.requests.post")
    def test_empty_session_is_a_no_op_success(self, mock_post):
        session_file = self._write_session([])
        self.assertTrue(self.uploader._upload_single_file(session_file))
        mock_post.assert_not_called()

    @patch("network.uploader.requests.post")
    def test_server_failure_is_reported_as_failure(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(500, "boom")

        self.assertFalse(self.uploader._upload_single_file(session_file))

    @patch("network.uploader.requests.post")
    def test_200_with_rejected_records_stays_pending_and_retries(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(
            200, json_data={
                "ingested": 0, "duplicate": 0,
                "rejected": [{"index": 0, "reason": "database unavailable"}],
            }
        )
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(session_file)

        self.uploader._process_upload_queue()

        self.assertTrue(os.path.exists(session_file))
        self.assertEqual(self.uploader.upload_queue.get_nowait(), session_file)
        self.assertEqual(self.uploader.upload_stats["failed_uploads"], 1)
        mock_post.assert_called_once()

    @patch("network.uploader.requests.post")
    def test_rejected_file_is_retried_then_archived_on_duplicate_receipt(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.side_effect = [
            FakeResponse(200, json_data={
                "ingested": 0, "duplicate": 0,
                "rejected": [{"index": 0, "reason": "temporary database failure"}],
            }),
            FakeResponse(200, json_data={"ingested": 0, "duplicate": 1, "rejected": []}),
            FakeResponse(200),  # ingest/finish
        ]
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(session_file)

        self.uploader._process_upload_queue()
        self.assertTrue(os.path.exists(session_file))
        self.uploader._process_upload_queue()

        self.assertFalse(os.path.exists(session_file))
        self.assertEqual(self.uploader.upload_queue.qsize(), 0)
        self.assertEqual(self.uploader.upload_stats["failed_uploads"], 1)
        self.assertEqual(self.uploader.upload_stats["successful_uploads"], 1)

    @patch("network.uploader.requests.post")
    def test_missing_acknowledgement_count_stays_pending(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(
            200, json_data={"ingested": 0, "duplicate": 0, "rejected": []}
        )
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(session_file)

        self.uploader._process_upload_queue()

        self.assertTrue(os.path.exists(session_file))
        self.assertEqual(self.uploader.upload_queue.get_nowait(), session_file)

    @patch("network.uploader.requests.post")
    def test_200_without_a_receipt_stays_pending(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(200)
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(session_file)

        self.uploader._process_upload_queue()

        self.assertTrue(os.path.exists(session_file))
        self.assertEqual(self.uploader.upload_queue.get_nowait(), session_file)

    @patch("network.uploader.requests.post")
    def test_duplicate_acknowledgement_archives_the_file(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(
            200, json_data={"ingested": 0, "duplicate": 1, "rejected": []}
        )

        self.uploader._upload_files([session_file])

        self.assertFalse(os.path.exists(session_file))
        self.assertTrue(os.path.exists(os.path.join(
            self.storage_dir, "uploaded", "session_test.json.gz"
        )))

    @patch("network.uploader.requests.post")
    def test_archive_failure_keeps_the_file_queued(self, mock_post):
        session_file = self._write_session([
            {"event_id": "evt-1", "timestamp": "2026-09-27T12:00:00+00:00",
             "type": "object_detection", "data": {}},
        ])
        mock_post.return_value = FakeResponse(
            200, json_data={"ingested": 1, "duplicate": 0, "rejected": []}
        )
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(session_file)

        with patch.object(self.uploader, "_move_uploaded_file", return_value=False):
            self.uploader._process_upload_queue()

        self.assertTrue(os.path.exists(session_file))
        self.assertEqual(self.uploader.upload_queue.get_nowait(), session_file)


class TestOutboxRecovery(UploaderTestCase):

    def test_start_recovers_existing_sessions_without_archived_files(self):
        pending = os.path.join(self.storage_dir, "session_pending.json")
        crashed = os.path.join(self.storage_dir, "session_crashed.json")
        for path in (pending, crashed):
            with open(path, "w") as f:
                json.dump({"events": []}, f)
        uploaded = os.path.join(self.storage_dir, "uploaded")
        os.makedirs(uploaded)
        with open(os.path.join(uploaded, "session_old.json.gz"), "wb") as f:
            f.write(b"backup")

        self.uploader.enabled = True
        with patch("network.uploader.threading.Thread") as thread:
            self.uploader.start()
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()

        self.assertEqual(self.uploader.upload_queue.qsize(), 2)
        self.assertEqual(self.uploader.queued_files, {pending, crashed})
        self.uploader.stop()

    def test_start_skips_the_currently_active_session(self):
        pending = os.path.join(self.storage_dir, "session_pending.json")
        active = os.path.join(self.storage_dir, "session_active.json")
        for path in (pending, active):
            with open(path, "w") as f:
                json.dump({"events": []}, f)

        self.uploader.active_session_path_provider = lambda: active
        self.uploader.enabled = True
        with patch("network.uploader.threading.Thread"):
            self.uploader.start()

        self.assertEqual(self.uploader.queued_files, {pending})
        self.uploader.stop()

    def test_start_does_not_queue_the_same_file_twice(self):
        pending = os.path.join(self.storage_dir, "session_pending.json")
        with open(pending, "w") as f:
            json.dump({"events": []}, f)
        self.uploader.enabled = True
        self.uploader.queue_file_for_upload(pending)

        with patch("network.uploader.threading.Thread"):
            self.uploader.start()

        self.assertEqual(self.uploader.upload_queue.qsize(), 1)
        self.uploader.stop()

    def test_setting_endpoint_starts_recovery_after_configuration(self):
        pending = os.path.join(self.storage_dir, "session_pending.json")
        with open(pending, "w") as f:
            json.dump({"events": []}, f)
        self.uploader.enabled = True
        self.uploader.endpoint_url = ""

        with patch("network.uploader.threading.Thread") as thread:
            self.uploader.start()
            thread.assert_not_called()
            self.uploader.set_endpoint("https://ci-server.example", "test-api-key")
            thread.assert_called_once()

        self.assertEqual(self.uploader.queued_files, {pending})
        self.uploader.stop()


class TestMoveUploadedFile(UploaderTestCase):
    """Archiving after a successful upload (PROJECT_PLAN.MD 13.7)"""

    def _write_plain_file(self, content=b'{"events": []}'):
        path = os.path.join(self.storage_dir, "session_test.json")
        with open(path, "wb") as f:
            f.write(content)
        return path

    def test_compresses_into_the_uploaded_folder_by_default(self):
        session_file = self._write_plain_file(b'{"events": [1, 2, 3]}')

        self.uploader._move_uploaded_file(session_file)

        self.assertFalse(os.path.exists(session_file))
        uploaded_path = os.path.join(self.storage_dir, "uploaded", "session_test.json.gz")
        self.assertTrue(os.path.exists(uploaded_path))
        with gzip.open(uploaded_path, "rb") as f:
            self.assertEqual(f.read(), b'{"events": [1, 2, 3]}')

    def test_leaves_the_file_uncompressed_when_disabled(self):
        self.config.set("storage.compression_enabled", False)
        self.uploader = NetworkUploader(self.config)
        session_file = self._write_plain_file()

        self.uploader._move_uploaded_file(session_file)

        self.assertFalse(os.path.exists(session_file))
        uploaded_path = os.path.join(self.storage_dir, "uploaded", "session_test.json")
        self.assertTrue(os.path.exists(uploaded_path))


if __name__ == '__main__':
    unittest.main()
