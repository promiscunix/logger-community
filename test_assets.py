"""Branded shell checks over real HTTP; every vault is temporary."""
import http.client
import json
import re
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from urllib.parse import urlencode

from server import Handler, WEB


class AssetHTTPTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        home = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(home.cleanup)
        home_patch = patch("server.Path.home", return_value=Path(home.name))
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.vault = self.root
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, payload=None, extra_headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Content-Type": "application/json", "X-Capture": "1",
                   "Origin": f"http://127.0.0.1:{self.server.server_port}"}
        headers.update(extra_headers or {})
        connection.request("POST" if payload is not None else "GET", path,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()

    def test_local_v2_roots_and_promotion_over_real_http(self):
        other = self.root / "Empty"
        other.mkdir()
        self.server.allow_roots = [self.root, other]
        self.server.local_chooser = False
        self.assertEqual(json.loads(self.request("/api/roots")[2])["roots"], [str(self.root), str(other)])
        self.assertEqual(self.request("/api/vault", {"path": str(other)})[0], 200)
        payload = dict(id=str(uuid4()), version=2, vault=str(other), mode="new", folder="", template="",
                       filename="{{DATE}}-{{TIME:HH_mm_ss_SSS}}", text='A "quoted" lead',
                       capturedAt="2026-11-17T23:05:06.007-08:00", progression=["Lead", "Finding"])
        code, _, body = self.request("/api/capture", payload)
        self.assertEqual(code, 200, body)
        path = json.loads(body)["path"]
        self.assertEqual(path, "2026-11-17-23_05_06_007.md")
        self.assertIn('type: Lead\n', (other / path).read_text())
        detail_url = "/api/note?" + urlencode({"vault": str(other), "note": path})
        detail = json.loads(self.request(detail_url)[2])
        (other / path).chmod(0o640)
        # Changing metadata makes the previous selection stale, even without a content edit.
        promote = payload | dict(id=str(uuid4()), mode="promote", note=path, revision=detail["revision"],
                                 title="Finding title", text="Developed body", folder="Missing", filename="ignored")
        self.assertEqual(self.request("/api/capture", promote)[0], 400)
        promote["revision"] = json.loads(self.request(detail_url)[2])["revision"]
        code, _, body = self.request("/api/capture", promote)
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["path"], path)
        content = (other / path).read_text()
        self.assertIn('type: Finding\n', content)
        self.assertIn('capture: "A \\"quoted\\" lead"\n', content)
        self.assertIn('# Finding title\n\nDeveloped body\n', content)
        self.assertEqual((other / path).stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.request("/api/capture", promote)[2], body)
        self.assertEqual(list(other.glob("*.md")), [other / path])
        self.server.proxy_origins = ["https://logger.example.test"]
        remote = {"Host": "logger.example.test", "Origin": "https://logger.example.test", "X-Forwarded-For": "192.0.2.1"}
        for url, data in [("/api/roots", None), ("/api/vault", {"path": str(other)}),
                          (detail_url, None), ("/api/capture", promote)]:
            self.assertEqual(self.request(url, data, remote)[0], 403)
        self.assertEqual(self.server.vault, self.root)

    def test_brand_assets_have_explicit_mime_types(self):
        assets = {
            "/assets/glass-emblem.png": "image/png",
            "/assets/flat-emblem.svg": "image/svg+xml",
            "/assets/fonts/Fredoka-Variable.ttf": "font/ttf",
            "/assets/fonts/SpaceGrotesk-Variable.ttf": "font/ttf",
            "/assets/fonts/JetBrainsMono-Variable.ttf": "font/ttf",
            "/assets/fonts/Fredoka-OFL.txt": "text/plain",
            "/assets/fonts/SpaceGrotesk-OFL.txt": "text/plain",
            "/assets/fonts/JetBrainsMono-OFL.txt": "text/plain",
        }
        for path, kind in assets.items():
            with self.subTest(path=path):
                code, headers, body = self.request(path)
                self.assertEqual(code, 200)
                self.assertEqual(headers["Content-Type"].split(";")[0], kind)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(body, (WEB / path[1:]).read_bytes())

    def test_asset_route_rejects_traversal_nonassets_and_external_symlinks(self):
        # Even existing files outside the public allowlist must not be served.
        web = self.root / "web"
        (web / "assets").mkdir(parents=True)
        (web / "assets/private.txt").write_text("Not public")
        outside = self.root / "outside.png"
        outside.write_bytes(b"Outside web")
        (web / "assets/glass-emblem.png").symlink_to(outside)
        with patch("server.WEB", web):
            for path in ["/assets/private.txt", "/assets/glass-emblem.png", "/assets/../outside.png",
                         "/assets/%2e%2e/outside.png", "/assets/%2e%2e%2foutside.png",
                         "/assets/fonts/../../server.py", "/server.py", "/assets/",
                         "/assets/missing.ttf"]:
                with self.subTest(path=path):
                    self.assertEqual(self.request(path)[0], 404)

    def test_cold_shell_cache_has_no_missing_assets(self):
        code, _, worker = self.request("/sw.js")
        self.assertEqual(code, 200)
        worker = worker.decode()
        self.assertIn("const cacheName = 'logger-shell-v10';", worker)
        cache = re.search(r"const assets = (\[[\s\S]*?\]);", worker)[1]
        paths = re.findall(r"'([^']+)'", cache)
        self.assertEqual(len(paths), len(set(paths)))
        required = {"/", "/app.js", "/style.css", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png",
                    "/assets/glass-emblem.png", "/assets/flat-emblem.svg",
                    "/assets/fonts/Fredoka-Variable.ttf", "/assets/fonts/SpaceGrotesk-Variable.ttf",
                    "/assets/fonts/JetBrainsMono-Variable.ttf"}
        self.assertTrue(required.issubset(paths))
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 200)
        html = self.request("/")[2].decode()
        css = self.request("/style.css")[2].decode()
        referenced = set(re.findall(r'(?:href|src)="(/[^"#]+)"', html))
        referenced.update(re.findall(r"url\(['\"]?([^)'\"]+)", css))
        self.assertTrue(referenced.issubset(paths), referenced - set(paths))

    def test_brand_manifest_and_real_png_dimensions(self):
        code, headers, body = self.request("/manifest.webmanifest")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"].split(";")[0], "application/manifest+json")
        manifest = json.loads(body)
        self.assertEqual(manifest["name"], "Logger · PromiscUnix")
        self.assertEqual(manifest["theme_color"], "#111019")
        self.assertEqual(manifest["background_color"], "#111019")
        for icon in manifest["icons"]:
            code, headers, png = self.request(icon["src"])
            self.assertEqual(code, 200)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            size = tuple(map(int, icon["sizes"].split("x")))
            self.assertEqual(struct.unpack(">II", png[16:24]), size)

    def test_real_capture_browse_and_readback_with_branded_shell(self):
        (self.root / "Logs").mkdir()
        (self.root / "Notes").mkdir()
        (self.root / "Templates").mkdir()
        (self.root / "Templates/Log_Template.md").write_text("{{VALUE}}\n")
        (self.root / "Templates/Reg_Note_Template.md").write_text('---\ntitle: "{{VALUE}}"\n---\n# {{VALUE}}\n')
        for mode, payload in [
            ("new", {"mode": "new", "folder": "Logs", "template": "Templates/Log_Template.md", "text": "Synthetic log"}),
            ("note", {"mode": "note", "title": "Synthetic title", "text": "First\nSecond"}),
        ]:
            with self.subTest(mode=mode):
                payload["id"] = str(uuid4())
                self.assertEqual(self.request("/")[0], 200)
                code, _, body = self.request("/api/capture", payload)
                self.assertEqual(code, 200)
                path = json.loads(body)["path"]
                self.assertIn(payload["text"], (self.root / path).read_text())
                retry_code, _, retry_body = self.request("/api/capture", payload)
                self.assertEqual(retry_code, 200)
                self.assertEqual(json.loads(retry_body)["path"], path)
                folder = str(Path(path).parent)
                code, _, body = self.request("/api/browse?folder=" + folder + "&titles=1")
                self.assertEqual(code, 200)
                self.assertIn(Path(path).name, json.loads(body)["notes"])
                if mode == "note":
                    self.assertEqual(json.loads(body)["titles"][Path(path).name], "Synthetic title")
                code, _, _ = self.request("/api/capture", {"mode": "append", "folder": folder,
                                                          "note": path, "text": "Appended\nsynthetic text"})
                self.assertEqual(code, 200)
                self.assertTrue((self.root / path).read_text().endswith("\n\nAppended\nsynthetic text\n"))
