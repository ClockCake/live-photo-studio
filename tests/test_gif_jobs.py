import asyncio
import io
import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

from PIL import Image
from starlette.datastructures import Headers

import server


async def call_app(url, *, fields=None, upload=None, asynchronous=False, payload=None):
    """通过 ASGI 提交真实的 multipart 表单，无需另装 HTTP 测试客户端。"""
    target = urlsplit(url)
    headers = []
    body = bytearray()
    if payload is not None:
        body.extend(json.dumps(payload).encode())
        headers.append((b"content-type", b"application/json"))
    elif fields is not None:
        boundary = "gif-test-boundary"
        for name, value in fields.items():
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        if upload is not None:
            filename, data = upload
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                        'Content-Type: application/octet-stream\r\n\r\n'.encode())
            body.extend(data + b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode())
        headers.extend([(b"content-type", f"multipart/form-data; boundary={boundary}".encode()),
                        (b"content-length", str(len(body)).encode())])
    if asynchronous:
        headers.append((b"prefer", b"respond-async"))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST" if fields is not None or payload is not None else "GET", "scheme": "http",
             "path": target.path, "query_string": target.query.encode(), "headers": headers}

    received = False

    async def receive():
        nonlocal received
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {"type": "http.request", "body": bytes(body), "more_body": False}

    messages = []

    async def send(message):
        messages.append(message)

    await server.app(scope, receive, send)
    response, *chunks = messages
    return response["status"], Headers(raw=response["headers"]), b"".join(chunk["body"] for chunk in chunks)


class GifJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await self.enterAsyncContext(server.app.router.lifespan_context(server.app))
        self.fields = {"mode": "text", "prompt": "纸船在波浪中轻轻摇晃", "openai_key": "personal-gif-test-key"}
        with io.BytesIO() as buffer:
            first = Image.new("RGB", (32, 32), "red")
            second = Image.new("RGB", (32, 32), "blue")
            first.save(buffer, format="GIF", save_all=True, append_images=[second], duration=200, loop=0)
            self.gif = buffer.getvalue()
        with io.BytesIO() as buffer:
            first.save(buffer, format="PNG")
            self.png = buffer.getvalue()

    async def test_text_and_reference_image_generate_downloadable_gifs(self):
        for mode in ("text", "image"):
            with self.subTest(mode=mode):
                fields = {**self.fields, "mode": mode, "openai_key": f"personal-{mode}-test-key"}
                upload = None
                if mode == "image":
                    fields["duration"] = "2.5"
                    upload = ("boat.png", self.png)

                def generate(destination, *, count, source, duration, prompt, user_api_key):
                    self.assertEqual(count, 1)
                    self.assertEqual((prompt, user_api_key), (fields["prompt"], fields["openai_key"]))
                    if upload is None:
                        self.assertIsNone(source)
                        self.assertEqual(duration, 3)
                    else:
                        self.assertEqual(source.read_bytes(), self.png)
                        self.assertEqual(duration, 2.5)
                    (destination / "Animation.gif").write_bytes(self.gif)
                    return ["Animation.gif"]

                with patch("server.generate_gifs", side_effect=generate) as provider:
                    status, _, started = await call_app("/api/gifs", fields=fields, upload=upload, asynchronous=True)
                    self.assertEqual(status, 202, started)
                    self.assertNotIn(fields["openai_key"].encode(), started)
                    status_url = json.loads(started)["status_url"]
                    await asyncio.gather(*server.app.state.tasks)
                    status, _, completed = await call_app(status_url)
                    self.assertEqual(status, 200, completed)
                    self.assertEqual((await call_app(status_url))[2], completed)
                    result = json.loads(completed)
                    self.assertEqual(result["items"][0]["filename"], "Animation.gif")
                    status, headers, content = await call_app(result["bundle_url"])
                    self.assertEqual((status, headers["content-type"]), (200, "application/zip"))
                    self.assertEqual(headers["content-disposition"], 'attachment; filename="Animations.zip"')
                    with ZipFile(io.BytesIO(content)) as bundle:
                        self.assertEqual(bundle.namelist(), ["Animation.gif"])
                        self.assertEqual(bundle.read("Animation.gif"), self.gif)
                    for link in ("preview_url", "download_url"):
                        status, headers, content = await call_app(result[link])
                        self.assertEqual((status, headers["content-type"], content), (200, "image/gif", self.gif))
                        self.assertEqual("attachment" in headers.get("content-disposition", ""), link == "download_url")
                    provider.assert_called_once()
                state = server.app.state
                self.assertNotIn(fields["openai_key"], repr(state.jobs))
                files = {file.name for file in (state.results / result["id"]).iterdir()}
                self.assertEqual(files, {"Animation.gif", "Animations.zip"})
                state.jobs[status_url.rsplit("/", 1)[-1]].expires_at = 0
                for url in (status_url, result["download_url"], result["preview_url"], result["bundle_url"]):
                    self.assertEqual((await call_app(url))[0], 404)

    async def test_validation_never_calls_the_model_or_uses_a_site_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "site-test-key"}), patch("server.generate_gifs") as provider:
            for changes, upload in [
                    ({"openai_key": ""}, None), ({"openai_key": " "}, None),
                    ({"prompt": " "}, None), ({"prompt": "字" * 301}, None),
                    ({"mode": "unknown"}, None), ({"mode": "image"}, None),
                    ({"mode": "text"}, ("boat.png", self.png)), ({"duration": "3.1"}, None),
                    ({"count": "0"}, None), ({"count": "11"}, None), ({"count": "1.5"}, None),
                    ({"count": ""}, None),
            ]:
                with self.subTest(changes=changes):
                    status, _, body = await call_app("/api/gifs", fields={**self.fields, **changes}, upload=upload)
                    self.assertIn(status, (400, 422), body)
                    self.assertIn("error", json.loads(body))
                    self.assertNotIn(self.fields["openai_key"].encode(), body)
            status, _, _ = await call_app("/api/gifs", fields={"mode": "text", "prompt": "云层缓缓移动"})
            self.assertEqual(status, 422)
            with patch("server.MAX_PHOTO_BYTES", len(self.png)):
                status, _, _ = await call_app("/api/gifs", fields={**self.fields, "mode": "image"},
                                              upload=("boat.png", self.png))
                self.assertEqual(status, 413)
            provider.assert_not_called()

    async def test_provider_failure_releases_capacity_after_cleaning_the_upload(self):
        with patch("server.generate_gifs", side_effect=server.AnimationError("测试项目额度不足", 429)) as provider:
            for _ in range(3):
                status, _, body = await call_app("/api/gifs", fields={**self.fields, "mode": "image"},
                                                 upload=("boat.png", self.png))
                self.assertEqual((status, json.loads(body)["error"]), (429, "测试项目额度不足"))
                self.assertNotIn(self.fields["openai_key"].encode(), body)
            self.assertEqual(provider.call_count, 3)
        self.assertEqual(list(server.app.state.results.iterdir()), [])

    async def test_existing_convert_endpoint_still_returns_paired_live_photo(self):
        with patch("server.generate_gifs") as provider, patch("server.generate_animation") as site_provider:
            wrong_form = {"animate": "1", "openai_key": self.fields["openai_key"]}
            status, _, body = await call_app("/api/convert", fields=wrong_form, upload=("boat.png", self.png))
            self.assertEqual(status, 422, body)
            self.assertNotIn(self.fields["openai_key"].encode(), body)
            site_provider.assert_not_called()

            status, _, body = await call_app("/api/convert", fields={"duration": "2"}, upload=("boat.gif", self.gif))
            self.assertEqual(status, 200, body)
            result = json.loads(body)
            self.assertTrue(result["image_url"].endswith("LivePhoto.jpg"))
            self.assertTrue(result["video_url"].endswith("LivePhoto.mov"))
            status, headers, content = await call_app(result["download_url"])
            self.assertEqual((status, headers["content-type"]), (200, "application/zip"))
            with ZipFile(io.BytesIO(content)) as archive:
                self.assertEqual(sorted(archive.namelist()), ["LivePhoto.jpg", "LivePhoto.mov"])
            provider.assert_not_called()

    async def test_batch_download_and_explicit_telegram_install(self):
        def generate(destination, *, count, **_):
            filenames = [f"Animation-{index:02d}.gif" for index in range(1, count + 1)]
            for name in filenames:
                (destination / name).write_bytes(self.gif)
            return filenames

        started, resume = threading.Event(), threading.Event()
        install_url = "https://t.me/addstickers/test_by_example_bot"
        details = {"bot_token": "12345:test-token", "user_id": "123456", "title": "小船"}

        def publish(gifs, *, bot_token, user_id, title, job_id):
            self.assertEqual((bot_token, user_id, title, job_id),
                             (details["bot_token"], int(details["user_id"]), details["title"], result["id"]))
            self.assertEqual([p.name for p in gifs], names)
            self.assertTrue(all(p.read_bytes() == self.gif for p in gifs))
            started.set()
            self.assertTrue(resume.wait(timeout=5))
            return install_url

        with patch("server.generate_gifs", side_effect=generate) as provider, \
                patch("server.publish_sticker_set", side_effect=publish) as publisher:
            status, _, content = await call_app("/api/gifs", fields={**self.fields, "count": "3"})
            self.assertEqual(status, 200, content)
            provider.assert_called_once()
            publisher.assert_not_called()
            result = json.loads(content)
            names = [item["filename"] for item in result["items"]]
            self.assertEqual(names, ["Animation-01.gif", "Animation-02.gif", "Animation-03.gif"])
            for item in result["items"]:
                status, headers, content = await call_app(item["preview_url"])
                self.assertEqual((status, headers["content-type"], content), (200, "image/gif", self.gif))
                self.assertNotIn("attachment", headers.get("content-disposition", ""))
            status, headers, content = await call_app(result["bundle_url"])
            self.assertEqual((status, headers["content-type"]), (200, "application/zip"))
            self.assertEqual(headers["content-disposition"], 'attachment; filename="Animations.zip"')
            with ZipFile(io.BytesIO(content)) as bundle:
                self.assertEqual(bundle.namelist(), names)
                self.assertTrue(all(bundle.read(name) == self.gif for name in names))

            url = f"/api/jobs/{result['id']}/telegram-stickers"
            for invalid in ({"user_id": "-1"}, {"user_id": "4503599627370496"},
                            {"bot_token": "x/bad"}, {"title": "  "}):
                self.assertEqual((await call_app(url, payload={**details, **invalid}))[0], 422)
            publisher.assert_not_called()
            pending = asyncio.create_task(call_app(url, payload=details))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                self.assertEqual((await call_app(url, payload=details))[0], 409)
            finally:
                resume.set()
            status, _, content = await pending
            self.assertEqual((status, json.loads(content)), (200, {"install_url": install_url}))
            self.assertNotIn(details["bot_token"], repr(server.app.state.jobs))
            self.assertFalse(server.app.state.jobs[result["id"]].publishing)
            publisher.assert_called_once()
            provider.assert_called_once()
            server.app.state.jobs[result["id"]].expires_at = 0
            self.assertEqual((await call_app(result["bundle_url"]))[0], 404)
            self.assertEqual((await call_app(url, payload=details))[0], 404)
