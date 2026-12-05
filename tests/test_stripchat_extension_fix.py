import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from io import BytesIO
from unittest.mock import patch, MagicMock

from app.core.database import Database
from app.core.media_grabber import MediaGrabber


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class _FakeHTTPResponse:
    def __init__(self, body: str, status: int = 200):
        self._data = body.encode("utf-8")
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class TestStripchatExtensionAndBackend(unittest.TestCase):
    def test_extension_background_allows_stripchat_streams_only_on_stripchat(self):
        bg_path = os.path.join(REPO_ROOT, "extension", "background.js").replace("\\", "/")
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('{bg_path}', 'utf8');
const noop = () => {{}};
const addListener = () => ({{ addListener: noop }});
const chromeMock = {{
  runtime: {{ onInstalled: {{ addListener: noop }}, onStartup: {{ addListener: noop }}, onMessage: {{ addListener: noop }} }},
  contextMenus: {{ removeAll: noop, create: noop, onClicked: {{ addListener: noop }} }},
  storage: {{ local: {{ get: noop }}, onChanged: {{ addListener: noop }}, session: {{ set: () => Promise.resolve(), remove: () => Promise.resolve(), get: () => Promise.resolve({{}}) }} }},
  downloads: {{ onCreated: {{ addListener: noop }}, onChanged: {{ addListener: noop }} }},
  tabs: {{ onRemoved: {{ addListener: noop }}, onUpdated: {{ addListener: noop }} }},
  webRequest: {{ onBeforeSendHeaders: {{ addListener: noop }}, onBeforeRequest: {{ addListener: noop }}, onHeadersReceived: {{ addListener: noop }} }},
  action: {{ setBadgeText: () => Promise.resolve(), setBadgeBackgroundColor: () => Promise.resolve() }},
}};
const ctx = vm.createContext({{ chrome: chromeMock, navigator: {{ userAgent: 'Chrome/131' }}, console, Map, Set, URL, TextEncoder, setTimeout, clearTimeout, btoa, fetch: noop }});
vm.runInContext(code, ctx);

const realMaster = 'https://edge-hls.doppiocdn.live/hls/12345678/master/12345678_auto.m3u8?psch=v1&pkey=test123';
const realVariant = 'https://b-hls-12.doppiocdn.com/hls/12345678/12345678_720p.m3u8?psch=v1&pkey=test123';
const blurredJunk = 'https://edge-hls.doppiocdn.live/hls/12345678/12345678_160p_blurred.m3u8';
const affiliateWidget = 'https://edge-hls.doppiocdn.live/hls/223164248/480p.m3u8_223164248';
const cpaStream = 'https://media-hls.doppiocdn.media/b-hls-14/cpa/v4/stream.m3u8';
const checkUrl = 'https://stripchat.com/checkUrl?x=1';

const results = {{
  onStripchatMasterBlocked: ctx.isAdOrJunkMedia(realMaster, '12345678_auto.m3u8', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onStripchatVariantBlocked: ctx.isAdOrJunkMedia(realVariant, '12345678_720p.m3u8', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onStripchatBlurredBlocked: ctx.isAdOrJunkMedia(blurredJunk, '12345678_160p_blurred.m3u8', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onStripchatAffiliateSuffixBlocked: ctx.isAdOrJunkMedia(affiliateWidget, '480p.m3u8_223164248', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onStripchatCpaBlocked: ctx.isAdOrJunkMedia(cpaStream, 'stream.m3u8', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onStripchatMouflonAdvertBlocked: ctx.isAdOrJunkMedia(realMaster, 'stream.m3u8', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0, m3u8Content: '#EXTM3U\\n#EXT-X-MOUFLON-ADVERT' }}),
  onStripchatCheckUrlBlocked: ctx.isAdOrJunkMedia(checkUrl, 'checkUrl', {{ tabUrl: 'https://stripchat.com/model_a', initiator: 'https://stripchat.com', frameId: 0 }}),
  onThirdPartyMasterBlocked: ctx.isAdOrJunkMedia(realMaster, '12345678_auto.m3u8', {{ tabUrl: 'https://example-movies.com/watch/1', initiator: 'https://stripchat.com', frameId: 5 }}),
  onThirdPartyVariantBlocked: ctx.isAdOrJunkMedia(realVariant, '12345678_720p.m3u8', {{ tabUrl: 'https://example-movies.com/watch/1', initiator: 'https://example-movies.com', frameId: 0 }}),
}};
console.log(JSON.stringify(results));
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout.strip())

        self.assertFalse(res["onStripchatMasterBlocked"])
        self.assertFalse(res["onStripchatVariantBlocked"])
        self.assertTrue(res["onStripchatBlurredBlocked"])
        self.assertTrue(res["onStripchatAffiliateSuffixBlocked"])
        self.assertTrue(res["onStripchatCpaBlocked"])
        self.assertTrue(res["onStripchatMouflonAdvertBlocked"])
        self.assertTrue(res["onStripchatCheckUrlBlocked"])
        self.assertTrue(res["onThirdPartyMasterBlocked"])
        self.assertTrue(res["onThirdPartyVariantBlocked"])

    def test_extract_stripchat_direct_via_cam_api_forwards_cookies_and_ua(self):
        seen_requests = []
        cam_json = json.dumps({
            "user": {"user": {"id": 987654, "isLive": True, "status": "public", "snapshotUrl": "https://img.strpst.com/snap.jpg"}},
            "cam": {"streamName": "987654", "isCamAvailable": True, "show": None}
        })

        def fake_urlopen(req, timeout=10, context=None):
            seen_requests.append((req.full_url, dict(req.header_items())))
            if "/api/front/v2/models/username/" in req.full_url:
                return _FakeHTTPResponse(cam_json)
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)

        fake_variants = [{
            "format_id": "1080p",
            "label": "1080p",
            "ext": "mp4",
            "height": 1080,
            "bitrate": 4500,
            "duration": 0,
            "filesize": -1,
            "url": "https://edge-hls.doppiocdn.live/hls/987654/master/987654_1080p.m3u8?psch=v1&pkey=B0p93vi8Uj6AYyZb",
            "is_live": True,
        }]

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch.object(MediaGrabber, "parse_m3u8_playlist", return_value=fake_variants) as mock_parse:
            info, err = MediaGrabber.extract_stripchat_direct(
                "https://stripchat.com/test_model",
                headers={"Cookie": "cf_clearance=abc123", "User-Agent": "CustomChrome/131"}
            )

        self.assertIsNone(err)
        self.assertIsNotNone(info)
        self.assertTrue(info["is_live"])
        self.assertEqual(info["title"], "Stripchat - test_model (Live)")
        self.assertEqual(len(info["formats"]), 1)
        self.assertTrue(any("/api/front/v2/models/username/test_model/cam" in u for u, _ in seen_requests))
        api_hdrs = {k.lower(): v for k, v in seen_requests[0][1].items()}
        self.assertEqual(api_hdrs.get("cookie"), "cf_clearance=abc123")
        self.assertEqual(api_hdrs.get("user-agent"), "CustomChrome/131")
        mock_parse.assert_called()

    def test_extract_stripchat_direct_handles_503_cloudflare_gracefully(self):
        def fake_urlopen(req, timeout=10, context=None):
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, BytesIO(b"cf 503"))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("app.core.hls_downloader.fetch_url_with_dpi_bypass", side_effect=urllib.error.HTTPError("https://stripchat.com/test", 503, "HTTP Error 503", {}, None)):
            info, err = MediaGrabber.get_media_info("https://stripchat.com/test_model")

        self.assertIsNone(info)
        self.assertIsNotNone(err)
        self.assertIn("503", err)
        self.assertIn("browser", err.lower())

    def test_extract_stripchat_direct_html_preloaded_state_fallback(self):
        state = {
            "viewCam": {
                "model": {"id": 555777, "isLive": True, "status": "public", "snapshotUrl": "https://img.strpst.com/555777.jpg"},
                "show": None
            },
            "configV3": {
                "initialCommon": {"hlsStreamHost": "doppiocdn.net"},
                "static": {"featureSettings": {"hlsFallback": {"fallbackDomains": ["doppiocdn.live"]}}}
            }
        }
        html_doc = f"<html><script>window.__PRELOADED_STATE__ = {json.dumps(state)};</script></html>"

        def fake_urlopen(req, timeout=10, context=None):
            if "/api/front/v2/models/" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
            return _FakeHTTPResponse(html_doc)

        fake_variants = [{
            "format_id": "720p",
            "label": "720p",
            "ext": "mp4",
            "height": 720,
            "bitrate": 2500,
            "duration": 0,
            "filesize": -1,
            "url": "https://edge-hls.doppiocdn.net/hls/555777/master/555777_720p.m3u8",
            "is_live": True,
        }]

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch.object(MediaGrabber, "parse_m3u8_playlist", return_value=fake_variants):
            info, err = MediaGrabber.extract_stripchat_direct("https://stripchat.com/html_model")

        self.assertIsNone(err)
        self.assertIsNotNone(info)
        self.assertIn("doppiocdn.net", info["m3u8_url"])
        self.assertTrue(info["is_live"])

    def test_database_recovers_if_directory_deleted_while_running(self):
        tmp_root = tempfile.mkdtemp()
        try:
            db_dir = os.path.join(tmp_root, ".zero_download")
            db_path = os.path.join(db_dir, "downloads.db")
            db = Database(db_path=db_path)
            db.set_setting("default_save_path", tmp_root)
            self.assertEqual(db.get_setting("default_save_path"), tmp_root)

            # Simulate directory deleted while background worker stays alive
            shutil.rmtree(db_dir)
            self.assertFalse(os.path.exists(db_dir))

            # Database should auto-recreate directory & schema instead of raising unable to open database file
            db.set_setting("default_save_path", tmp_root)
            self.assertEqual(db.get_setting("default_save_path"), tmp_root)

            # Simulate 0-byte empty DB file (e.g. sqlite3 connect on empty/corrupted file)
            with open(db_path, "wb"):
                pass
            self.assertEqual(os.path.getsize(db_path), 0)
            db.set_setting("default_save_path", db_dir)
            self.assertEqual(db.get_setting("default_save_path"), db_dir)
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

    def test_hls_inspector_rejects_cpa_advert_playlist(self):
        from app.core.hls_downloader import HLSInspector
        ad_m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:3\n"
            "#EXT-X-MOUFLON-ADVERT\n"
            "#EXTINF:4.0,\n"
            "https://media-hls.doppiocdn.media/b-hls-05/cpa/v4/seg0.ts\n"
            "#EXT-X-ENDLIST\n"
        )
        res = HLSInspector.probe(
            "https://media-hls.doppiocdn.media/b-hls-05/cpa/v4/stream.m3u8",
            headers={"m3u8_content": ad_m3u8},
        )
        self.assertFalse(res.get("success"))
        self.assertIn("iklan", res.get("error", "").lower())

    def test_live_m3u8_mouflon_file_not_overwritten_by_psch(self):
        import base64, hashlib
        from app.core.hls_downloader import HLSWorker

        real_part = "12345_part0.mp4"
        key_hash = hashlib.sha256(b"QueB4cai9boJa5a").digest()
        enc = bytes(b ^ key_hash[i % len(key_hash)] for i, b in enumerate(real_part.encode("utf-8")))
        mouflon_b64 = base64.b64encode(enc).decode("ascii")[::-1]

        playlist = (
            "#EXTM3U\n"
            "#EXT-X-TARGETDURATION:2\n"
            "#EXT-X-MEDIA-SEQUENCE:1\n"
            f"#EXT-X-MOUFLON:FILE:{mouflon_b64}\n"
            "#EXT-X-MOUFLON:PSCH:v2:ignored_token\n"
            "#EXTINF:2.0,\n"
            "https://b-hls-05.doppiocdn.media/hls/999/media.mp4\n"
        )
        worker = HLSWorker("https://b-hls-05.doppiocdn.media/hls/999/999_720p.m3u8", os.path.join(tempfile.gettempdir(), "test_sc.mp4"), is_live=True)
        parsed = worker._parse_live_m3u8(playlist, "https://b-hls-05.doppiocdn.media/hls/999/999_720p.m3u8")
        self.assertEqual(len(parsed["segments"]), 1)
        self.assertIn(real_part, parsed["segments"][0]["url"])

    def test_live_cpa_ad_stream_recovers_from_fallback_and_never_loops_forever(self):
        from app.core.hls_downloader import HLSWorker

        tmp_dir = tempfile.mkdtemp()
        try:
            out_mp4 = os.path.join(tmp_dir, "out.mp4")
            ad_url = "https://media-hls.doppiocdn.media/b-hls-05/cpa/v4/stream.m3u8"
            real_url = "https://edge-hls.doppiocdn.live/hls/999/999_720p.m3u8?pkey=test"

            # 1. Without fallback/page recovery, ad URL must fail immediately instead of looping
            w_fail = HLSWorker(ad_url, out_mp4, is_live=True)
            self.assertFalse(w_fail._run_as_live_stream())
            self.assertIn("iklan", w_fail._last_error.lower())

            # 2. With fallback URL, _recover_real_live_stream_url promotes the non-ad stream
            real_m3u8 = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nseg0.ts\n#EXT-X-ENDLIST\n"
            w_rec = HLSWorker(ad_url, out_mp4, headers={"fallback_urls": [real_url]}, is_live=True)
            with patch.object(w_rec, "_fetch_url_with_info", return_value=(real_m3u8, real_url)):
                rec_u, rec_txt = w_rec._recover_real_live_stream_url(ad_url)
            self.assertEqual(rec_u, real_url)
            self.assertIn("#EXTM3U", rec_txt)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_add_dialog_handles_none_filesize_from_infinity_json(self):
        """Regression: JSON.stringify(Infinity) produces null/None in Python; AddDownloadDialog must not TypeError."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from app.core.downloader import DownloadEngine
        from app.core.speed_limiter import SpeedLimiter
        from app.ui.add_dialog import AddDownloadDialog

        app = QApplication.instance() or QApplication([])
        tmp_dir = tempfile.mkdtemp()
        try:
            db = Database(os.path.join(tmp_dir, "t.db"))
            engine = DownloadEngine(db=db, speed_limiter=SpeedLimiter(0))
            variants = [
                {
                    "url": "https://b-hls-05.doppiocdn.media/hls/12345/12345_720p.m3u8",
                    "master_url": "https://edge-hls.doppiocdn.live/hls/12345/master/12345_auto.m3u8",
                    "label": "720p",
                    "resolution": "720p",
                    "bitrate": None,
                    "filesize": None,
                    "total_bytes": None,
                    "duration": None,
                    "is_hls": True,
                    "is_live": True,
                }
            ]
            dlg = AddDownloadDialog(
                engine,
                initial_url="https://b-hls-05.doppiocdn.media/hls/12345/12345_720p.m3u8",
                default_save_dir=tmp_dir,
                initial_filename="Stripchat - Thesssssy (Live) [720p].mp4",
                initial_filesize=None,
                initial_headers={"is_hls": "true", "is_live": "true"},
                skip_probe=True,
                initial_resolution="720p",
                initial_bitrate=None,
                variants=variants,
            )
            self.assertEqual(dlg.initial_filesize, -1)
            self.assertEqual(dlg.current_bitrate, 0)
            self.assertEqual(dlg.cmb_resolution.count(), 1)
            dlg.close()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_extension_content_js_handles_infinity_duration_and_dedups_live_streams(self):
        content_path = os.path.join(REPO_ROOT, "extension", "content.js").replace("\\", "/")
        node_script = f"""
const fs = require('fs');
const src = fs.readFileSync('{content_path}', 'utf8');
// Extract formatBytes, formatBitrate, formatDuration functions for direct unit testing
const fnMatch = src.match(/function formatBytes[\\s\\S]*?function formatDuration\\(sec\\)[\\s\\S]*?\\n  \\}}/);
if (!fnMatch) throw new Error('helpers not found');
const ctx = {{}};
const wrapper = new Function('return (function() {{ ' + fnMatch[0] + '; return {{ formatBytes, formatBitrate, formatDuration }}; }})()');
const helpers = wrapper();
const out = {{
  bytesInf: helpers.formatBytes(Infinity),
  bytesNaN: helpers.formatBytes(NaN),
  bytesOk: helpers.formatBytes(1048576),
  durInf: helpers.formatDuration(Infinity),
  durNaN: helpers.formatDuration(NaN),
  durOk: helpers.formatDuration(125),
}};
console.log(JSON.stringify(out));
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout.strip())
        self.assertEqual(res["bytesInf"], "--")
        self.assertEqual(res["bytesNaN"], "--")
        self.assertEqual(res["bytesOk"], "1 MB")
        self.assertEqual(res["durInf"], "--:--")
        self.assertEqual(res["durNaN"], "--:--")
        self.assertEqual(res["durOk"], "2:05")

    def test_hls_worker_try_recover_live_stream_switches_edge_and_appends_pkey(self):
        from app.core.hls_downloader import HLSWorker

        worker = HLSWorker.__new__(HLSWorker)
        worker.url = "https://b-hls-05.doppiocdn.media/hls/12345/12345.m3u8"
        worker.headers = {"Referer": "https://stripchat.com/"}
        worker._update_task_url = MagicMock()
        worker._is_ad_playlist_url = lambda u: "/cpa/" in (u or "")
        worker._resolve_working_fallback_stream = lambda: None
        worker._recover_real_live_stream_url = lambda bad: (
            "https://edge-hls.doppiocdn.com/hls/12345/12345_720p.m3u8",
            "#EXTM3U\n#EXTINF:2.0,\nseg1.mp4\n",
        )

        rec_u, rec_txt, audio_u = worker._try_recover_live_stream(worker.url, None)
        self.assertIsNotNone(rec_u)
        self.assertIn("pkey=B0p93vi8Uj6AYyZb", rec_u)
        self.assertIn("#EXTINF", rec_txt)
        self.assertIsNone(audio_u)
        self.assertEqual(worker.url, rec_u)
        worker._update_task_url.assert_called_once_with(rec_u)

    def test_progress_dialog_live_badge_not_clipped_to_42px(self):
        from PyQt6.QtWidgets import QApplication
        from app.core.models import DownloadTask, DownloadStatus
        from app.ui.progress_dialog import DownloadProgressDialog

        app = QApplication.instance() or QApplication([])
        task = DownloadTask(
            id="t-live-badge",
            url="https://edge-hls.doppiocdn.com/hls/12345/12345.m3u8",
            filename="Stripchat - Demo (Live).mp4",
            save_path=os.path.join(tempfile.gettempdir(), "Stripchat_Demo.mp4"),
            total_bytes=-1,
            downloaded_bytes=2048,
            status=DownloadStatus.DOWNLOADING,
            headers={"is_live": "true", "is_hls": "true"},
        )
        engine = MagicMock()
        engine.tasks = {task.id: task}
        engine.speed_limiter = None
        engine.task_speed_limiters = {}
        engine.get_segment_progress.return_value = []
        dlg = DownloadProgressDialog(task, engine)
        try:
            dlg._refresh_stats()
            self.assertEqual(dlg.val_resume.text(), "Live HLS")
            self.assertGreaterEqual(dlg.val_resume.minimumWidth(), 48)
            self.assertGreater(dlg.val_resume.maximumWidth(), 42)
            self.assertIn("Live (", dlg.val_eta.text())
        finally:
            dlg.timer.stop()
            dlg.close()

    def test_segment_worker_retries_http_429_and_completes(self):
        import threading
        from email.message import Message
        from app.core.models import Segment
        from app.core.segment import SegmentWorker

        tmp_dir = tempfile.mkdtemp()
        try:
            target_file = os.path.join(tmp_dir, "out.bin")
            seg = Segment(index=0, start_byte=0, end_byte=4, downloaded_bytes=0)
            pause_ev = threading.Event()
            pause_ev.set()
            cancel_ev = threading.Event()
            finished = []

            class _Resp:
                def __init__(self, payload: bytes):
                    self.payload = payload
                    self.headers = {"Content-Length": str(len(payload))}
                    self._pos = 0
                    self.fp = None

                def read(self, n=-1):
                    if self._pos >= len(self.payload):
                        return b""
                    chunk = self.payload[self._pos:self._pos + n] if n > 0 else self.payload[self._pos:]
                    self._pos += len(chunk)
                    return chunk

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            hdrs = Message()
            hdrs["Retry-After"] = "0"
            err_429 = urllib.error.HTTPError("https://example.com/file.bin", 429, "Too Many Requests", hdrs, None)

            opener = MagicMock()
            opener.open.side_effect = [err_429, _Resp(b"hello")]

            worker = SegmentWorker(
                url="https://example.com/file.bin",
                target_path=target_file,
                segment=seg,
                speed_limiter=None,
                pause_event=pause_ev,
                cancel_event=cancel_ev,
                on_bytes_received=lambda n: None,
                on_finished=lambda idx, ok, err: finished.append((idx, ok, err)),
                max_retries=2,
            )
            worker._get_opener = lambda: opener
            worker._interruptible_sleep = lambda s: True
            worker.run()

            self.assertEqual(finished, [(0, True, None)])
            with open(target_file, "rb") as f:
                self.assertEqual(f.read(), b"hello")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
