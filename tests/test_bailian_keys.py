import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

from bailian_video import PhotoVideoError, generate_video


class BailianKeyTests(unittest.TestCase):
    def test_personal_and_site_tasks_keep_their_own_credentials(self):
        jobs = [(None, "site-test", "workspace.cn-beijing.maas.aliyuncs.com"),
                ("personal-a", "personal-a", "dashscope.aliyuncs.com"),
                ("personal-b", "personal-b", "dashscope.aliyuncs.com")]
        all_submitted = Barrier(len(jobs), timeout=5)
        requests = {}

        def mock_api(opener, req, timeout):
            auth = req.get_header("Authorization")
            host = urlsplit(req.full_url).hostname
            if req.get_method() == "POST":
                task = auth.removeprefix("Bearer ")
                requests[task] = (auth, host)
                all_submitted.wait()
                return {"task_id": task, "task_status": "PENDING"}
            task = req.full_url.rsplit("/", 1)[1]
            self.assertEqual((auth, host), requests[task])
            return {"task_status": "SUCCEEDED", "video_url": "https://example.invalid/test.mp4"}

        env = {"DASHSCOPE_API_KEY": "site-test", "DASHSCOPE_WORKSPACE_ID": "workspace"}
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, env), \
                patch("bailian_video._api", side_effect=mock_api), patch("bailian_video._POLL_INTERVAL", 0), \
                patch("bailian_video._download") as download:
            source = Path(temp) / "source.jpg"
            Image.new("RGB", (240, 240)).save(source)
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                pending = [pool.submit(generate_video, source, Path(temp) / f"{task}.mp4", duration=2, user_api_key=key)
                           for key, task, _ in jobs]
                for future in pending:
                    future.result()
            self.assertEqual(requests, {task: (f"Bearer {task}", host) for _, task, host in jobs})
            self.assertEqual(download.call_count, len(jobs))
            self.assertEqual(os.environ["DASHSCOPE_API_KEY"], "site-test")

    def test_invalid_personal_key_never_uses_site_balance(self):
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "site-test"}), patch("bailian_video._api") as api:
            for invalid in ("", "has internal spaces", "a\nb"):
                with self.subTest(invalid=invalid), self.assertRaises(PhotoVideoError):
                    generate_video(Path("unused"), Path("unused"), duration=3, user_api_key=invalid)
            api.assert_not_called()
