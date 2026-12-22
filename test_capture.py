import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from server import Handler, save


class CaptureTest(unittest.TestCase):
    def test_browse_view_properties_body_and_legacy_detail(self):
        text = '---\ntype: Lead\ncapture: "Raw capture"\naliases: ["First", "Second"]\nreviewed: false\n---\n# Heading\n\n<script>alert(1)</script>\nEnd\n'
        path = self.root / "Logs/view.md"
        path.write_text(text)
        code, body = self.request("GET", "/api/note?note=Logs/view.md&view=1")
        self.assertEqual(code, 200)
        detail = json.loads(body)
        self.assertEqual(detail["path"], "Logs/view.md")
        self.assertEqual(detail["properties"]["aliases"], ["First", "Second"])
        self.assertEqual(detail["properties"]["capture"], "Raw capture")
        self.assertEqual(detail["body"], '# Heading\n\n<script>alert(1)</script>\nEnd\n')
        self.assertFalse(detail["fallback"])
        legacy = json.loads(self.request("GET", "/api/note?note=Logs/view.md")[1])
        self.assertEqual(set(legacy), {"capture", "type", "revision", "body"})
        self.assertEqual(legacy["revision"], detail["revision"])
        self.assertEqual(path.read_text(), text)

    def test_browse_view_plain_markdown_and_unsupported_yaml(self):
        path = self.root / "Logs/view.md"
        for text in ['# Ordinary\n\nFull body\n', '---\ncapture: |\n  multiline\ncustom:\n  nested: yes\n---\n# Full body\n', '---\nunclosed: true\n']:
            path.write_text(text)
            code, body = self.request("GET", "/api/note?note=Logs/view.md&view=1")
            self.assertEqual(code, 200)
            detail = json.loads(body)
            if text.startswith('---'):
                self.assertTrue(detail["fallback"])
                self.assertEqual(detail["body"], '# Full body\n' if '# Full body' in text else '')
                self.assertEqual(detail["editable"], '# Full body' in text)
                self.assertEqual(detail["properties"], {})
                self.assertEqual(self.request("GET", "/api/note?note=Logs/view.md")[0], 400)
            else:
                self.assertFalse(detail["fallback"])
                self.assertEqual(detail["body"], text)
            self.assertEqual(path.read_text(), text)

    def test_edit_lossless_roundtrip_and_header_changes(self):
        path = self.root / "Logs/edit.md"
        samples = [b'plain without newline', 'Café\u2028still one line'.encode(),
                   b'---\n---', b'---\r\n---\r\n',
                   '\ufeff---\r\n# comment\r\ncustom:\r\n  nested: café\r\n...\r\nBody'.encode(),
                   b'---\ncapture: |\n  unknown YAML\n---\nBody',
                   b'---\ntype: Lead\ncapture: "Original thought"\n---\nWorking body']
        for original in samples:
            with self.subTest(original=original):
                path.write_bytes(original)
                path.chmod(0o640)
                info = path.stat()
                detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
                self.assertTrue(detail["editable"])
                self.assertIsInstance(detail["yaml"], str)
                payload = dict(vault=str(self.root), note="Logs/edit.md", **{
                    key: detail[key] for key in ("revision", "yaml", "hasYaml", "body")})
                code, response = self.request("POST", "/api/edit", payload)
                self.assertEqual(code, 200, response)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(path.stat().st_mode & 0o777, 0o640)
                self.assertEqual((path.stat().st_uid, path.stat().st_gid), (info.st_uid, info.st_gid))
                updated = json.loads(response)
                self.assertEqual(updated, json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1]))
                payload.update(revision=updated["revision"], body=updated["body"] + ' changed')
                code, response = self.request("POST", "/api/edit", payload)
                self.assertEqual(code, 200)
                if updated.get("capture") == "Original thought":
                    self.assertEqual(json.loads(response)["capture"], "Original thought")
                    self.assertEqual(path.read_bytes(), original + b' changed')
                self.assertTrue(path.read_bytes().endswith(b' changed'))
                self.assertEqual(self.request("POST", "/api/edit", payload)[0], 409)
        detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
        payload = dict(vault=str(self.root), note="Logs/edit.md", revision=detail["revision"],
                       yaml="", hasYaml=False, body="Only body")
        self.assertEqual(self.request("POST", "/api/edit", payload)[0], 200)
        self.assertEqual(path.read_bytes(), b'Only body')
        detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
        payload.update(revision=detail["revision"], yaml='type: Lead\ncapture: "Kept"', hasYaml=True)
        code, response = self.request("POST", "/api/edit", payload)
        self.assertEqual(code, 200, response)
        self.assertEqual(json.loads(response)["type"], "Lead")
        self.assertEqual(json.loads(response)["capture"], "Kept")

    def test_edit_data_permissions_and_boundaries(self):
        path = self.root / "Logs/edit.md"
        path.write_text('Original')
        detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
        payload = dict(vault=str(self.root), note="Logs/edit.md", revision=detail["revision"],
                       yaml="", hasYaml=False, body="Changed")
        for changes in [dict(revision=None), dict(revision=""), dict(revision=1), dict(vault=None),
                        dict(vault="relative"), dict(vault="/not/allowed"), dict(note="../escape.md"),
                        dict(note="Logs/missing.md"), dict(body=None), dict(yaml=[]), dict(hasYaml=1),
                        dict(yaml="hidden", hasYaml=False), dict(yaml="---\ninjected", hasYaml=True),
                        dict(body="nul\x00"), dict(body="x" * (1024 * 1024 + 1))]:
            with self.subTest(changes=str(changes)[:100]):
                code, response = self.request("POST", "/api/edit", payload | changes)
                self.assertGreaterEqual(code, 400)
                self.assertIn("error", json.loads(response))
                self.assertEqual(path.read_text(), "Original")
        for kwargs in [dict(origin=None), dict(origin="http://evil.test")]:
            self.assertEqual(self.request("POST", "/api/edit", payload, **kwargs)[0], 403)
        other = self.root / "Other"
        (other / "Logs").mkdir(parents=True)
        (other / "Logs/edit.md").write_text("Original")
        self.allow_roots = [other]
        self.assertEqual(self.request("POST", "/api/edit", payload | dict(vault=str(other)))[0], 409)
        self.assertEqual((other / "Logs/edit.md").read_text(), "Original")
        path.chmod(0o440)
        self.assertEqual(self.request("POST", "/api/edit", payload)[0], 403)
        path.chmod(0o640)
        for hard in (False, True):
            alias = self.root / "Logs/alias.md"
            os.link(path, alias) if hard else alias.symlink_to(path)
            self.assertGreaterEqual(self.request("POST", "/api/edit", payload | dict(note="Logs/alias.md"))[0], 400)
            alias.unlink()
        path.write_text('---\nunclosed: true\n')
        detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
        self.assertFalse(detail["editable"])
        self.assertGreaterEqual(self.request("POST", "/api/edit", payload | dict(revision=detail["revision"]))[0], 400)

    def test_edit_ownership_eligibility_without_changing_file_owners(self):
        from server import writable_note
        path = self.root / "Logs/owned.md"
        path.write_text('---\ntype: Lead\ncapture: "Shared"\n---\nBody')
        info = path.stat()
        for uid, gid, groups, allowed in [
                (info.st_uid + 1, info.st_gid, [info.st_gid], False),
                (info.st_uid, info.st_gid + 1, [], False),
                (info.st_uid, info.st_gid, [], True),
                (info.st_uid, info.st_gid + 1, [info.st_gid], True),
                (0, info.st_gid + 1, [], True)]:
            with self.subTest(uid=uid, gid=gid, groups=groups), \
                    patch("server.os.geteuid", return_value=uid), \
                    patch("server.os.getegid", return_value=gid), \
                    patch("server.os.getgroups", return_value=groups), \
                    patch("server.os.access", return_value=True):
                self.assertEqual(writable_note(path, info), allowed)
                code, response = self.request("GET", "/api/note?note=Logs/owned.md&view=1")
                self.assertEqual(code, 200)
                detail = json.loads(response)
                self.assertEqual(detail["editable"], allowed)
                if not allowed:
                    self.assertIn("ownership", detail["readOnlyReason"])
                    payload = dict(vault=str(self.root), note="Logs/owned.md", revision=detail["revision"],
                                   yaml=detail["yaml"], hasYaml=True, body="Changed")
                    with patch("server.os.fchown", side_effect=AssertionError("Must reject before chown")):
                        code, response = self.request("POST", "/api/edit", payload)
                    self.assertEqual(code, 403)
                    self.assertIn("ownership", json.loads(response)["error"])
        self.assertEqual(path.read_text(), '---\ntype: Lead\ncapture: "Shared"\n---\nBody')

    def test_edit_atomic_failure_and_concurrent_requests(self):
        from concurrent.futures import ThreadPoolExecutor
        path = self.root / "Logs/edit.md"
        path.write_text('Original')
        detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
        payload = dict(vault=str(self.root), note="Logs/edit.md", revision=detail["revision"],
                       yaml="", hasYaml=False, body="Changed")
        with patch("server.os.replace", side_effect=OSError("Publication failure")):
            self.assertGreaterEqual(self.request("POST", "/api/edit", payload)[0], 400)
        self.assertEqual(path.read_text(), "Original")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.request("POST", "/api/edit", payload)[0], range(2)))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(path.read_text(), "Changed")
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_edit_detects_external_changes_before_publication(self):
        path = self.root / "Logs/edit.md"
        original = b'---\r\ncustom:\r\n  nested: yes\r\n---\r\nOriginal'
        make_temporary = tempfile.mkstemp
        for mutation in ("content", "delete", "symlink", "hardlink", "folder"):
            with self.subTest(mutation=mutation):
                path.write_bytes(original)
                detail = json.loads(self.request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
                payload = dict(vault=str(self.root), note="Logs/edit.md", revision=detail["revision"],
                               yaml=detail["yaml"], hasYaml=True, body="Changed")
                outside = self.root / "outside.md"
                outside.write_text("Untouched")
                def mutate(*args, **kwargs):
                    if mutation == "content":
                        path.write_text("External edit")
                    elif mutation == "delete":
                        path.unlink()
                    elif mutation == "symlink":
                        path.unlink()
                        path.symlink_to(outside)
                    elif mutation == "hardlink":
                        os.link(path, self.root / "hard.md")
                    else:
                        path.parent.rename(self.root / "Held")
                        path.parent.symlink_to(self.root, target_is_directory=True)
                    return make_temporary(*args, **kwargs)
                with patch("server.tempfile.mkstemp", side_effect=mutate):
                    code, response = self.request("POST", "/api/edit", payload)
                self.assertGreaterEqual(code, 400, response)
                self.assertEqual(outside.read_text(), "Untouched")
                if mutation == "delete":
                    self.assertFalse(path.exists())
                elif mutation == "content":
                    self.assertEqual(path.read_text(), "External edit")
                elif mutation == "hardlink":
                    self.assertEqual(path.read_bytes(), original)
                    (self.root / "hard.md").unlink()
                elif mutation == "folder":
                    path.parent.unlink()
                    (self.root / "Held").rename(path.parent)
                    self.assertEqual(path.read_bytes(), original)
                if path.is_symlink():
                    path.unlink()
                self.assertFalse(list(path.parent.glob('.edit-*')))

    def test_edit_real_http_roundtrip_and_old_apis(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        path = self.root / "Logs/edit.md"
        path.write_bytes(b'---\r\ntype: Lead\r\ncapture: "Original"\r\n---\r\nPrior body')
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.vault = self.root
        httpd.allow_roots = []
        httpd.local_chooser = False
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        authority = "127.0.0.1:" + str(httpd.server_port)
        def request(method, url, payload=None, **overrides):
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            headers = {"Content-Type": "application/json", "X-Capture": "1", "Origin": "http://" + authority}
            headers.update(overrides)
            try:
                connection.request(method, url, json.dumps(payload) if payload is not None else None, headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()
        try:
            code, detail = request("GET", "/api/note?note=Logs/edit.md&view=1")
            self.assertEqual(code, 200)
            payload = dict(vault=str(self.root), note="Logs/edit.md", revision=detail["revision"],
                           yaml=detail["yaml"], hasYaml=True, body="Edited café")
            self.assertEqual(request("POST", "/api/edit", payload, **{"X-Capture": "0"})[0], 403)
            self.assertEqual(request("POST", "/api/edit", payload, Origin="https://" + authority)[0], 403)
            self.assertEqual(request("POST", "/api/edit", payload | dict(vault="/wrong/vault"))[0], 400)
            code, saved = request("POST", "/api/edit", payload)
            self.assertEqual(code, 200, saved)
            self.assertEqual(saved, request("GET", "/api/note?note=Logs/edit.md&view=1")[1])
            self.assertEqual(path.read_bytes(), b'---\r\ntype: Lead\r\ncapture: "Original"\r\n---\r\n' + 'Edited café'.encode())
            self.assertEqual(request("POST", "/api/edit", payload)[0], 409)
            self.assertEqual(set(request("GET", "/api/note?note=Logs/edit.md")[1]), {"capture", "type", "body", "revision"})
            self.assertEqual(request("POST", "/api/capture", self.payload | dict(mode="append", note="Logs/edit.md", text="Appended"))[0], 200)
            detail = request("GET", "/api/note?note=Logs/edit.md")[1]
            promotion = dict(mode="promote", note="Logs/edit.md", revision=detail["revision"], title="Finding", text="Developed", template="", progression=["Lead", "Finding"])
            self.assertEqual(request("POST", "/api/capture", promotion)[0], 200)
            self.assertIn('capture: "Original"', path.read_text())
            self.assertIn('type: Finding', path.read_text())
        finally:
            httpd.shutdown()
            thread.join(timeout=5)
            httpd.server_close()

    def test_edit_public_origin_real_http(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        public = "https://logger.example.test"
        host = "backend.example.test:8443"
        path = self.root / "Logs/public.md"
        path.write_text("Original")
        other = self.root / "Other"
        other.mkdir()
        (other / "note.md").write_text("Other original")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.vault = self.root
        httpd.allow_roots = [self.root]
        httpd.local_chooser = True
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        def request(method, url, payload=None, headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            body = json.dumps(payload).encode() if payload is not None else b""
            fields = headers if headers is not None else [("Host", host), ("Origin", public),
                ("Sec-Fetch-Site", "same-origin"), ("X-Capture", "1"), ("Content-Type", "application/json")]
            try:
                connection.putrequest(method, url, skip_host=True)
                for key, value in fields:
                    connection.putheader(key, value)
                connection.putheader("Content-Length", str(len(body)))
                connection.endheaders(body)
                response = connection.getresponse()
                result = response.status, json.loads(response.read())
                self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                return result
            finally:
                connection.close()
        fields = [("Host", host), ("Origin", public), ("Sec-Fetch-Site", "same-origin"),
                  ("X-Capture", "1"), ("Content-Type", "application/json")]
        try:
            self.assertEqual(request("GET", "/api/context")[0], 403)
            httpd.proxy_origins = ["https://" + host]
            detail = request("GET", "/api/note?note=Logs/public.md&view=1")[1]
            payload = dict(vault=str(self.root), note="Logs/public.md", revision=detail["revision"],
                           yaml="", hasYaml=False, body="Public edit")
            self.assertEqual(request("POST", "/api/edit", payload)[0], 403)
            self.assertEqual(path.read_text(), "Original")
            httpd.edit_origins = [public]
            for key, value in [("Origin", None), ("Origin", "null"), ("Origin", public + "/"),
                               ("Origin", public + ".evil.test"), ("Origin", "http://logger.example.test"),
                               ("Origin", public + ":443"), ("Sec-Fetch-Site", "cross-site"),
                               ("X-Capture", "0"), ("Content-Type", "text/plain"),
                               ("Host", "logger.example.test")]:
                with self.subTest(key=key, value=value):
                    changed = [(k, value if k == key else v) for k, v in fields if k != key or value is not None]
                    self.assertEqual(request("POST", "/api/edit", payload, changed)[0], 403)
                    self.assertEqual(path.read_text(), "Original")
            for key, value in fields + [("Content-Length", "1")]:
                with self.subTest(duplicate=key):
                    self.assertEqual(request("POST", "/api/edit", payload, fields + [(key, value)])[0], 403)
            self.assertEqual(request("POST", "/api/edit", payload | dict(vault=str(other)))[0], 403)
            self.assertEqual(request("POST", "/api/vault", {"path": str(other)})[0], 403)
            from urllib.parse import urlencode
            self.assertEqual(request("GET", "/api/note?" + urlencode({"vault": str(other), "note": "note.md"}))[0], 403)
            self.assertEqual(request("POST", "/api/capture", self.payload | dict(vault=str(other)))[0], 403)
            self.assertFalse(request("GET", "/api/context")[1]["chooser"])
            self.assertEqual(request("GET", "/api/roots")[0], 403)
            forged = [(k, "https://evil.test" if k == "Origin" else v) for k, v in fields]
            self.assertEqual(request("POST", "/api/edit", payload, forged + [
                ("Forwarded", 'host="logger.example.test";proto=https'),
                ("X-Forwarded-Host", "logger.example.test"), ("X-Forwarded-Proto", "https")])[0], 403)
            code, saved = request("POST", "/api/edit", payload, fields + [("X-Forwarded-Host", "ignored.test")])
            self.assertEqual(code, 200, saved)
            self.assertEqual(path.read_text(), "Public edit")
            self.assertEqual(request("POST", "/api/edit", payload)[0], 409)
            self.assertEqual(path.read_text(), "Public edit")
            httpd.edit_origins = []
            self.assertEqual(request("POST", "/api/edit", payload)[0], 403)
            for authority, origin in [(host, "https://" + host),
                                      ("127.0.0.1:" + str(httpd.server_port), "http://127.0.0.1:" + str(httpd.server_port))]:
                payload["revision"] = request("GET", "/api/note?note=Logs/public.md&view=1")[1]["revision"]
                direct = [(k, authority if k == "Host" else origin if k == "Origin" else v) for k, v in fields]
                self.assertEqual(request("POST", "/api/edit", payload, direct)[0], 200)
            for fetch in [None, "none"]:
                payload["revision"] = request("GET", "/api/note?note=Logs/public.md&view=1")[1]["revision"]
                direct = [(k, fetch if k == "Sec-Fetch-Site" else "https://" + host if k == "Origin" else v)
                          for k, v in fields if k != "Sec-Fetch-Site" or fetch is not None]
                self.assertEqual(request("POST", "/api/edit", payload, direct)[0], 200)
            self.assertEqual((other / "note.md").read_text(), "Other original")
        finally:
            httpd.shutdown()
            thread.join(timeout=5)
            httpd.server_close()

    def test_edit_origin_configuration_validation(self):
        import subprocess
        import sys
        from server import edit_origin
        for value in ["https://logger.example.test", "https://example.com:8443", "https://[::1]:443"]:
            self.assertEqual(edit_origin(value), value)
        for value in ["", "null", "http://example.com", "https://*.example.com", "https://example.com/",
                      "https://user@example.com", "https://example.com?", "https://example.com#",
                      "https://example.com:0", "https://example.com:65536", "https://example.com:",
                      "https://example..com", "https://-example.com", "https://example.com https://evil.test",
                      "https://example.com\n", "https://example.com\\evil"]:
            with self.subTest(value=value):
                result = subprocess.run([sys.executable, "-B", "server.py", "--vault", str(self.root),
                                         "--port", "0", "--edit-origin", value], capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b"--edit-origin", result.stderr)
        import http.client
        import re
        import select
        public = "https://logger.example.test"
        second = "https://other.example.com:8443"
        path = self.root / "Logs/cli.md"
        path.write_text("CLI original")
        process = subprocess.Popen([sys.executable, "-B", "server.py", "--vault", str(self.root), "--port", "0",
                                    "--proxy-origin", "https://backend.example.test:8443",
                                    "--edit-origin", public, "--edit-origin", second],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertTrue(select.select([process.stdout], [], [], 3)[0], "Server did not start")
            line = process.stdout.readline().decode()
            port = int(re.search(r"127\.0\.0\.1:(\d+)", line)[1])
            for origin in [public, second]:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    connection.request("GET", "/api/note?note=Logs/cli.md&view=1")
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    detail = json.loads(response.read())
                    payload = dict(vault=str(self.root), note="Logs/cli.md", revision=detail["revision"],
                                   yaml="", hasYaml=False, body=origin)
                    connection.request("POST", "/api/edit", json.dumps(payload), {
                        "Host": "backend.example.test:8443", "Origin": origin,
                        "Sec-Fetch-Site": "same-origin", "X-Capture": "1", "Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200, response.read())
                    self.assertEqual(path.read_text(), origin)
                finally:
                    connection.close()
        finally:
            process.terminate()
            process.communicate(timeout=3)

    def test_browse_view_vault_boundary(self):
        (self.root / "Logs/visible.md").write_text("Visible")
        (self.root / ".private.md").write_text("Private")
        (self.root / "Logs/link.md").symlink_to(self.root / ".private.md")
        os.link(self.root / ".private.md", self.root / "Logs/hard.md")
        from urllib.parse import urlencode
        for name in ["../outside.md", "/etc/passwd", ".private.md", "Logs/link.md", "Logs/hard.md", "Templates", "missing.md"]:
            self.assertEqual(self.request("GET", "/api/note?" + urlencode({"note": name, "view": "1"}))[0], 400)
        self.assertEqual(self.request("GET", "/api/note?note=Logs/visible.md&view=1&vault=/not/allowed")[0], 400)

    def test_browse_view_full_large_body(self):
        text = '# Full note\n' + 'Long body with no truncation.\n' * 40000
        (self.root / "Logs/large.md").write_text(text)
        code, body = self.request("GET", "/api/note?note=Logs/large.md&view=1")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["body"], text)
        self.assertFalse(json.loads(body)["promotionSupported"])
        self.assertEqual(self.request("GET", "/api/note?note=Logs/large.md")[0], 400)

    def test_browse_view_revision_guards_same_file_promotion(self):
        path = self.root / "Logs/view.md"
        original = '---\ntype: Lead\ncapture: "Original"\naliases: ["Kept alias"]\ncustom: kept\n---\nPrior body\n'
        path.write_text(original)
        detail = json.loads(self.request("GET", "/api/note?note=Logs/view.md&view=1")[1])
        payload = dict(mode="promote", note="Logs/view.md", revision=detail["revision"], title="Finding title",
                       text="Developed body", template="", progression=["Lead", "Finding"])
        path.write_text(original + "Changed after viewing\n")
        self.assertEqual(self.request("POST", "/api/capture", payload)[0], 400)
        self.assertTrue(path.read_text().endswith("Changed after viewing\n"))
        detail = json.loads(self.request("GET", "/api/note?note=Logs/view.md&view=1")[1])
        code, body = self.request("POST", "/api/capture", payload | {"revision": detail["revision"]})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["path"], "Logs/view.md")
        saved = path.read_text()
        for text in ['type: Finding', 'capture: "Original"', 'Kept alias', 'custom: kept', 'Prior body', 'Changed after viewing', 'Developed body']:
            self.assertIn(text, saved)
        self.assertEqual(list((self.root / "Logs").iterdir()), [path])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home_temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(self.home_temp.cleanup)
        self.home = Path(self.home_temp.name)
        home_patch = patch("server.Path.home", return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.receipt_path = self.home / ".logger-receipts" / (hashlib.sha256(str(self.root.resolve()).encode()).hexdigest() + ".sqlite3")
        (self.root / "Logs").mkdir()
        (self.root / "Templates").mkdir()
        self.template = self.root / "Templates/Log_Template.md"
        self.template.write_text('---\ndateCreated: <%tp.file.creation_date("YYYY-MM-DD[T]HH:mm:ss") %>\n---\n{{VALUE:thought|type:multiline|label:Thought?}}\n')
        self.payload = dict(mode="new", folder="Logs", template="Templates/Log_Template.md", text="First\nsecond {{VALUE}}")
        self.now = datetime(2026, 11, 18, 6, 3, 4)

    def request(self, method, url, payload=None, *, host="localhost", origin="http://localhost", peer="127.0.0.1", forwarded=False, binding=None):
        body = json.dumps(payload).encode() if payload else b""
        headers = f"Host: {host}\r\nContent-Type: application/json\r\nX-Capture: 1\r\nContent-Length: {len(body)}\r\n"
        if origin is not None:
            headers += f"Origin: {origin}\r\n"
        if forwarded:
            headers += "X-Forwarded-For: 192.0.2.1\r\n"
        if binding:
            headers += f"X-Logger-Vault: {binding}\r\n"
        handler = Handler.__new__(Handler)
        handler.rfile = io.BytesIO(f"{method} {url} HTTP/1.0\r\n{headers}\r\n".encode() + body)
        handler.wfile = io.BytesIO()
        handler.server = SimpleNamespace(vault=self.root, allow_roots=getattr(self, "allow_roots", []),
                                         local_chooser=getattr(self, "local_chooser", False), server_port=80)
        handler.client_address = (peer, 12345)
        handler.log_message = lambda *args: None
        handler.handle_one_request()
        head, content = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), content

    def test_new_and_collision(self):
        first = save(self.root, self.payload, self.now)
        self.assertEqual(first, "Logs/2026-11-18-06_3_4.md")
        self.assertEqual((self.root / first).read_text(), '---\ndateCreated: 2026-11-18T06:03:04\n---\nFirst\nsecond {{VALUE}}\n')
        self.template.write_text("{{VALUE}}")
        second = save(self.root, self.payload, self.now)
        self.assertEqual(second, first[:-3] + "-2.md")
        self.assertEqual((self.root / second).read_text(), self.payload["text"] + "\n")

    def test_http_capture_append_and_browse(self):
        code, body = self.request("POST", "/api/capture", self.payload)
        self.assertEqual(code, 200)
        note = json.loads(body)["path"]
        original = (self.root / note).read_bytes()
        code, _ = self.request("POST", "/api/capture", dict(self.payload, mode="append", note=note, text="Next"))
        self.assertEqual(code, 200)
        self.assertEqual((self.root / note).read_bytes(), original + b"\nNext\n")
        code, body = self.request("GET", "/api/browse?folder=Logs")
        self.assertEqual(json.loads(body)["notes"], [Path(note).name])
        self.assertEqual(code, 200)
        self.assertEqual(self.request("GET", "/api/browse?folder=..")[0], 400)

    def test_shell_assets(self):
        code, manifest = self.request("GET", "/manifest.webmanifest")
        self.assertEqual(code, 200)
        for path in ["/", "/style.css", "/app.js", "/sw.js"] + [icon["src"] for icon in json.loads(manifest)["icons"]]:
            self.assertEqual(self.request("GET", path)[0], 200)

    def test_regular_note_and_append_by_title(self):
        (self.root / "Notes").mkdir()
        (self.root / "Templates/Reg_Note_Template.md").write_text(
            '---\ntitle: "{{VALUE}}"\naliases:\n  - "{{VALUE}}"\n---\n# {{VALUE}}\n')
        title = 'Ideas for "Logger"'
        payload = dict(mode="note", title=title, text="My first idea.")
        code, body = self.request("POST", "/api/capture", payload)
        self.assertEqual(code, 200)
        note = Path(json.loads(body)["path"])
        self.assertEqual(note.parent.as_posix(), "Notes")
        self.assertIn(f'# {title}\n\nMy first idea.', (self.root / note).read_text())
        (self.root / "Notes/123.md").write_text("---\ntitle:\n---\n# Another idea\n")
        code, body = self.request("GET", "/api/browse?folder=Notes&titles=1")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["titles"], {note.name: title, "123.md": "Another idea"})
        code, _ = self.request("POST", "/api/capture", dict(mode="append", folder="Notes",
                                note=note.as_posix(), text="More ideas"))
        self.assertEqual(code, 200)
        self.assertTrue((self.root / note).read_text().endswith("\n\nMore ideas\n"))
        self.assertEqual(self.request("POST", "/api/capture", payload | {"text": ""})[0], 200)
        self.assertEqual(self.request("POST", "/api/capture", payload | {"title": " "})[0], 400)

    def test_retry_after_lost_capture_response(self):
        new = dict(self.payload, id="b28d41d2-74d9-4af1-aa32-02e605258b34")
        first = self.request("POST", "/api/capture", new)
        self.assertEqual(first[0], 200)
        self.assertEqual(self.request("POST", "/api/capture", new), first)
        note = json.loads(first[1])["path"]
        append = dict(new, mode="append", note=note, text="Retried append",
                      id="0e2e6e05-8500-45be-905a-396a1b8bf295")
        for _ in range(2):
            self.assertEqual(self.request("POST", "/api/capture", append)[0], 200)
        self.assertEqual((self.root / note).read_text().count("Retried append"), 1)
        self.assertEqual(list((self.root / "Logs").iterdir()), [self.root / note])

    def test_permission_changes_never_replay_notes_or_appends(self):
        from server import capture
        for mode in ("note", "append"):
            for changed in ("vault", "ancestor"):
                with self.subTest(mode=mode, changed=changed):
                    ancestor = self.root / (mode + "-" + changed)
                    ancestor.mkdir(mode=0o700)
                    vault = ancestor / "vault"
                    vault.mkdir(mode=0o700)
                    (vault / "Logs").mkdir()
                    payload = dict(version=2, id=str(uuid4()), mode=mode, folder="Logs", template="",
                                   title="Only once", text="One saved effect", note="Logs/existing.md",
                                   capturedAt="2026-11-17T23:05:06.007-08:00")
                    if mode == "append":
                        (vault / payload["note"]).write_text("Original\n")
                    result = capture(vault, payload, self.now)
                    saved = (vault / result).read_bytes()
                    target = vault if changed == "vault" else ancestor
                    for permissions in (0o777, 0o700):
                        target.chmod(permissions)
                        self.assertEqual(capture(vault, payload, self.now), result)
                        self.assertEqual((vault / result).read_bytes(), saved)
                        self.assertEqual(list((vault / "Logs").iterdir()), [vault / result])
                    expected = self.home / ".logger-receipts" / (hashlib.sha256(str(vault.resolve()).encode()).hexdigest() + ".sqlite3")
                    self.assertTrue(expected.is_file())
                    self.assertFalse((vault / ".logger-receipts").exists())

    def test_reject_invalid_capture(self):
        for changes in [dict(text=" "), dict(folder="../"), dict(template="missing.md"),
                        dict(mode="append", note="Templates/Log_Template.md")]:
            self.assertEqual(self.request("POST", "/api/capture", self.payload | changes)[0], 400)
        self.assertEqual(list((self.root / "Logs").iterdir()), [])

    def test_restricted_vault_selection_is_local_scoped_and_symlink_safe(self):
        other = self.root / "Empty"
        other.mkdir()
        self.allow_roots = [other]
        code, body = self.request("POST", "/api/vault", {"path": str(other)})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["vault"], str(other))
        self.assertEqual(list(other.iterdir()), [])
        for kwargs in [dict(origin="http://evil.test"), dict(peer="192.0.2.1"),
                       dict(host="machine.example.test", origin="http://machine.example.test"), dict(forwarded=True)]:
            self.assertEqual(self.request("POST", "/api/vault", {"path": str(other)}, **kwargs)[0], 403)
        self.assertEqual(self.request("POST", "/api/vault", {"path": str(self.root.parent)})[0], 400)
        (other / "escape").symlink_to(self.root, target_is_directory=True)
        self.assertEqual(self.request("POST", "/api/vault", {"path": str(other / "escape")})[0], 400)
        code, body = self.request("GET", "/api/roots")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["roots"], [str(other)])

    def test_configured_creation_in_empty_root_uses_capture_time_and_safe_format(self):
        payload = dict(version=2, mode="new", folder="", template="", text="Offline thought",
                       capturedAt="2026-11-17T23:05:06.007-08:00", filename="{{DATE}}-{{TIME:HH_mm_ss_SSS}}")
        path = save(self.root, payload, self.now)
        self.assertEqual(path, "2026-11-17-23_05_06_007.md")
        self.assertEqual((self.root / path).read_text(), "Offline thought\n")
        self.assertEqual(save(self.root, payload, self.now), "2026-11-17-23_05_06_007-2.md")
        note = save(self.root, payload | dict(mode="note", folder="Logs", title="A title", text="Body",
                    filename="note-{{DATE}}"), self.now)
        self.assertEqual(note, "Logs/note-2026-11-17.md")
        self.assertIn("# A title\n\nBody", (self.root / note).read_text())
        for changes in [dict(filename="../escape"), dict(filename="{{UNKNOWN}}"), dict(filename=".hidden"),
                        dict(filename="bad/name"), dict(capturedAt="not-a-date")]:
            with self.assertRaises(ValueError):
                save(self.root, payload | changes, self.now)

    def test_new_leads_have_one_working_body_preserving_template_content(self):
        from logger_notes import Document
        for stages, header in [(["Lead", "Finding"], ""), (["Seed", "Idea"], ""),
                               ([], 'type: Lead\ncapture: "{{VALUE}}"\n'),
                               ([], 'capture: "{{VALUE}}"\n'), ([], 'type: Lead\n')]:
            for body in ["", "Keep template\n", "Keep template\n{{VALUE}}\n"]:
                with self.subTest(stages=stages, header=header, body=body):
                    self.template.write_text('---\n' + header + 'tags: [keep]\n---\n' + body)
                    payload = dict(version=2, mode="new", folder="Logs", template="Templates/Log_Template.md",
                                   text='Raw "thought": # yes', progression=stages,
                                   capturedAt="2026-11-17T23:05:06.007-08:00")
                    path = save(self.root, payload, self.now)
                    doc = Document((self.root / path).read_text())
                    self.assertEqual(doc.values["capture"], payload["text"])
                    self.assertEqual(doc.body.count(payload["text"]), 1)
                    if body:
                        self.assertIn("Keep template\n", doc.body)
                    self.assertEqual(doc.values["tags"], ["keep"])

    def test_custom_templates_quote_capture_and_populate_finding(self):
        # Read-only source templates were inspected; these isolated fixtures match their shape.
        self.template.write_text('---\ntype: Lead\ndateCreated: <%tp.file.creation_date("YYYY-MM-DD[T]HH:mm:ss") %>\n'
                                 'reviewed: false\nfinished: false\ncapture: "{{VALUE}}"\n---')
        payload = dict(version=2, mode="new", folder="Logs", template="Templates/Log_Template.md",
                       text='A "thought": yes\n---\ntype: injected', capturedAt="2026-11-17T23:05:06.007-08:00",
                       progression=["Lead", "Finding", "Brief", "Dossier", "Operation"])
        path = save(self.root, payload, self.now)
        contents = (self.root / path).read_text()
        self.assertIn('type: Lead\n', contents)
        self.assertIn('capture: ' + json.dumps(payload["text"]) + '\n', contents)
        self.assertIn('dateCreated: 2026-11-17T23:05:06-08:00\n', contents)
        self.template.write_text('---\ntype: Finding\ntitle: "{{VALUE}}"\naliases:\n  - "{{VALUE}}"\n'
                                 'dateCreated: <% tp.file.creation_date("YYYY-MM-DD[T]HH:mm:ss") %>\n'
                                 'tags: []\nsource:\nrelated:\ncategory:\nsummary:\n---\n### {{VALUE}}\n')
        title = 'A "finding": useful'
        path = save(self.root, payload | dict(mode="note", title=title, text="Editable body"), self.now)
        contents = (self.root / path).read_text()
        self.assertIn('type: Finding\n', contents)
        self.assertIn('title: ' + json.dumps(title) + '\n', contents)
        self.assertIn('aliases: [' + json.dumps(title) + ']\n', contents)
        self.assertIn('### ' + title + '\n\nEditable body', contents)
        self.assertNotIn("{{VALUE}}", contents)

    def test_promote_keeps_path_properties_body_mode_and_rejects_stale_replay(self):
        path = self.root / "Logs/original.md"
        original = ('---\ntype: lead\ndateCreated: 2020-01-02T03:04:05\nreviewed: true\nfinished: false\n'
                    'capture: "Original capture"\ncustom: keep me\ntags: [old]\naliases:\n  - "Existing alias"\n---\nExisting body\n')
        path.write_text(original)
        path.chmod(0o640)
        self.template.write_text('---\ntype: Finding\ntitle: "{{VALUE}}"\naliases:\n  - "{{VALUE}}"\n'
                                 'tags: []\nsource:\nsummary:\n---\n### {{VALUE}}\n')
        code, body = self.request("GET", "/api/note?note=Logs/original.md")
        self.assertEqual(code, 200)
        detail = json.loads(body)
        self.assertEqual(detail["capture"], "Original capture")
        payload = dict(id="988098df-f90c-440b-809a-ad852b6c0043", version=2, vault=str(self.root), mode="promote",
                       note="Logs/original.md", revision=detail["revision"], title='Developed "idea"', text="Edited body",
                       template="Templates/Log_Template.md", progression=["Lead", "Finding", "Brief"],
                       folder="Notes-does-not-exist", filename="different", capturedAt="2026-11-17T23:05:06.007-08:00")
        import fcntl
        import os
        flock = fcntl.flock
        def nfs_lock(stream, operation):
            flags = fcntl.fcntl(stream, fcntl.F_GETFL)
            self.assertEqual(flags & os.O_ACCMODE, os.O_RDWR)
            self.assertFalse(flags & (os.O_APPEND | os.O_TRUNC))
            return flock(stream, operation)
        with patch("server.fcntl.flock", side_effect=nfs_lock):
            response = self.request("POST", "/api/capture", payload)
        self.assertEqual(response[0], 200, response[1])
        self.assertEqual(json.loads(response[1])["path"], "Logs/original.md")
        content = path.read_text()
        for text in ['type: Finding\n', 'capture: "Original capture"\n', 'reviewed: true\n', 'finished: false\n',
                     'dateCreated: 2020-01-02T03:04:05\n', 'custom: keep me\n', 'tags: [old]\n', 'source:\n',
                     'summary:\n', 'title: "Developed \\"idea\\""\n', 'aliases: ["Developed \\"idea\\"", "Existing alias"]\n',
                     '### Developed "idea"\n', 'Edited body', 'Existing body\n']:
            self.assertIn(text, content)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(list((self.root / "Logs").iterdir()), [path])
        self.assertEqual(self.request("POST", "/api/capture", payload), response)
        self.assertEqual(path.read_text(), content)
        self.assertEqual(self.request("POST", "/api/capture", payload | {"title": "Replayed change"})[0], 400)
        self.assertEqual(self.request("POST", "/api/capture", payload | {"id": "c0d914cb-742d-49b4-9bbe-8d8c999003de"})[0], 400)

    def test_full_body_promotion_replaces_only_body_and_guards_revision(self):
        from logger_notes import Document
        from server import note_detail
        path = self.root / "Logs/working.md"
        original = ('---\ntype: Lead\ncapture: "Raw capture"\ndateCreated: 2020-01-01\n'
                    'reviewed: true\nfinished: false\ntags: [old]\naliases: [old]\ncustom: keep\nrevision: keep\n---\n'
                    'Edited-away text\n\nAppended passage\n')
        path.write_text(original)
        self.template.write_text('---\ntype: Finding\nsource:\ntags: []\n---\n### {{VALUE}}\n')
        detail = note_detail(self.root, "Logs/working.md")
        payload = dict(mode="promote", note="Logs/working.md", revision=detail["revision"],
                       template="Templates/Log_Template.md", title="Finding title", bodyMode="replace",
                       text="Rewritten working body\n\nAppended passage", progression=["Lead", "Finding"])
        for invalid in ["append", None, False]:
            with self.subTest(bodyMode=invalid), self.assertRaises(ValueError):
                save(self.root, payload | {"bodyMode": invalid}, self.now)
            self.assertEqual(path.read_text(), original)
        path.write_text(original + "Newer external append\n")
        with self.assertRaises(ValueError):
            save(self.root, payload, self.now)
        self.assertTrue(path.read_text().endswith("Newer external append\n"))
        payload["revision"] = note_detail(self.root, "Logs/working.md")["revision"]
        self.assertEqual(save(self.root, payload, self.now), "Logs/working.md")
        doc = Document(path.read_text())
        self.assertEqual(doc.body, '### Finding title\n\n' + payload["text"] + '\n')
        before = Document(original)
        for key in ["capture", "dateCreated", "reviewed", "finished", "tags", "custom", "revision"]:
            self.assertEqual(doc.fields[key], before.fields[key])
        self.assertEqual(doc.values["aliases"], ["Finding title", "old"])
        self.assertEqual(doc.values["type"], "Finding")
        self.assertIn("source", doc.fields)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_ambiguous_properties_and_symlink_aliases_never_write(self):
        from server import note_detail, revision
        path = self.root / "Logs/lead.md"
        payload = dict(mode="promote", note="Logs/lead.md", title="Title", text="Body", template="",
                       progression=["Lead", "Finding"])
        for block in ['type: lead\ntype: finding', 'type: lead\ncustom: &anchor yes',
                      'type: lead\ncustom:\n  nested: value', 'type: lead\ncapture: |\n  multiline',
                      'type: lead\naliases: ["broken, list]', 'type: lead\ncustom: value # comment', 'type: lead\naliases: false']:
            original = '---\n' + block + '\ncapture: "safe"\n---\nKeep body\n'
            path.write_text(original)
            with self.assertRaises(ValueError):
                save(self.root, payload | {"revision": revision(path.read_bytes(), path.stat())}, self.now)
            self.assertEqual(path.read_text(), original)
        path.write_text('---\ntype: lead\ncapture: "safe"\n---\nKeep body\n')
        (self.root / "alias").symlink_to(self.root / "Logs", target_is_directory=True)
        with self.assertRaises(ValueError):
            save(self.root, self.payload | {"folder": "alias"}, self.now)
        detail = note_detail(self.root, "Logs/lead.md")
        original = path.read_bytes()
        with patch("server.os.replace", side_effect=OSError("Synthetic publication failure")):
            with self.assertRaises(OSError):
                save(self.root, payload | {"revision": detail["revision"]}, self.now)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["lead.md"])

    def test_swapped_destination_cannot_publish_outside_root(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        make_temporary = tempfile.NamedTemporaryFile
        def swap(*args, **kwargs):
            (self.root / "Logs").rename(self.root / "Held")
            (self.root / "Logs").symlink_to(outside.name, target_is_directory=True)
            return make_temporary(*args, **kwargs)
        with patch("server.tempfile.NamedTemporaryFile", side_effect=swap):
            try:
                save(self.root, self.payload, self.now)
            except (OSError, ValueError):
                pass
        self.assertEqual(list(Path(outside.name).iterdir()), [])

    def test_promotion_picker_filters_first_type_and_uses_capture_fallback(self):
        (self.root / "Logs/one.md").write_text('---\ntype: lead\ncapture: "A captured idea"\n---\n')
        (self.root / "Logs/two.md").write_text('---\ntype: finding\ntitle: "Already developed"\n---\n')
        (self.root / "Logs/ambiguous.md").write_text('---\ntype: lead\ntype: finding\n---\n')
        code, body = self.request("GET", "/api/browse?folder=Logs&titles=1&type=lead")
        self.assertEqual(code, 200)
        result = json.loads(body)
        self.assertEqual(result["notes"], ["one.md"])
        self.assertEqual(result["titles"], {"one.md": "A captured idea"})

    def test_lead_properties_round_trip_unicode_line_separators_and_bom(self):
        from server import note_detail
        self.template.write_text('\ufeff---\ntype: Lead\ncapture: "{{VALUE}}"\n---\n')
        text = 'Café\u0085second\u2028third\u2029fourth'
        payload = dict(version=2, mode="new", folder="Logs", template="Templates/Log_Template.md", text=text,
                       capturedAt="2026-11-17T23:05:06.007-08:00", progression=["Lead", "Finding"])
        path = save(self.root, payload, self.now)
        self.assertTrue((self.root / path).read_bytes().startswith(b'\xef\xbb\xbf---\n'))
        self.assertEqual(note_detail(self.root, path)["capture"], text)

    def test_property_parser_rejects_ambiguous_sequence_layouts(self):
        from logger_notes import Document
        for field in ['aliases: []\n  - mixed', 'aliases: null\n  - mixed',
                      'aliases:\n  - first\n    - nested', 'aliases: [old]\n  - mixed']:
            with self.subTest(field=field), self.assertRaises(ValueError):
                Document('---\ntype: Lead\ncapture: "safe"\n' + field + '\n---\nBody\n')
        with self.assertRaises(ValueError):
            Document('---\ntype: Lead\ncapture: "safe"\n  ---\nBody\n')

    def test_root_picker_does_not_follow_a_swapped_allowed_directory(self):
        from server import selected_vault
        from urllib.parse import urlencode
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "Private folder").mkdir()
        allowed = self.root / "Allowed"
        allowed.mkdir()
        self.allow_roots = [allowed]
        def swap(server, name):
            result = selected_vault(server, name)
            allowed.rename(self.root / "Held")
            allowed.symlink_to(outside.name, target_is_directory=True)
            return result
        with patch("server.selected_vault", side_effect=swap):
            code, body = self.request("GET", "/api/roots?" + urlencode({"path": str(allowed)}))
        self.assertEqual(code, 400)
        self.assertNotIn(b"Private folder", body)

    def test_nondefault_vault_write_requires_explicit_same_origin(self):
        other = self.root / "Empty"
        other.mkdir()
        self.allow_roots = [other]
        payload = dict(version=2, vault=str(other), mode="new", folder="", template="", text="Synthetic",
                       capturedAt="2026-11-17T23:05:06.007-08:00")
        self.assertEqual(self.request("POST", "/api/capture", payload, origin=None)[0], 403)
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(self.request("POST", "/api/capture", payload)[0], 200)

    def test_receipt_symlink_cannot_write_outside_vault(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "untouched.sqlite3"
        target.touch()
        (self.root / ".logger-receipts.sqlite3").symlink_to(target)
        code, _ = self.request("POST", "/api/capture", self.payload | {"id": "7f11c0e5-eb06-4f9c-8c31-ab4e625ceabd"})
        self.assertEqual(code, 400)
        self.assertEqual(target.read_bytes(), b"")
        self.assertEqual(list((self.root / "Logs").iterdir()), [])

    def test_receipts_use_private_pinned_directory(self):
        from server import receipt_database
        self.root.chmod(0o777)
        private = self.receipt_path.parent
        connect = sqlite3.connect
        def swap(path, *args, **kwargs):
            self.assertTrue(private.is_dir())
            self.assertEqual(private.stat().st_mode & 0o777, 0o700)
            (self.root / ".logger-receipts.sqlite3-journal").symlink_to(self.template)
            (self.root / ".logger-receipts").symlink_to(self.root / "Logs", target_is_directory=True)
            return connect(path, *args, **kwargs)
        with patch("server.sqlite3.connect", side_effect=swap):
            with receipt_database(self.root) as db:
                db.execute("CREATE TABLE isolated (value TEXT)")
                db.commit()
        self.assertEqual(list((self.root / "Logs").iterdir()), [])
        self.assertEqual(len(list(private.glob("*.sqlite3"))), 1)

    def test_legacy_receipts_are_read_only_and_keep_old_retry_schema(self):
        from server import capture
        legacy = self.root / ".logger-receipts.sqlite3"
        payload = self.payload | {"id": "7f11c0e5-eb06-4f9c-8c31-ab4e625ceabd"}
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("CREATE TABLE receipts (id TEXT PRIMARY KEY, path TEXT)")
            db.execute("INSERT INTO receipts VALUES (?, ?)", (payload["id"], "Logs/already-saved.md"))
        original = legacy.read_bytes()
        self.assertEqual(capture(self.root, payload, self.now), "Logs/already-saved.md")
        self.assertEqual(legacy.read_bytes(), original)
        self.assertEqual(list((self.root / "Logs").iterdir()), [])
        self.assertTrue(self.receipt_path.is_file())

    def test_legacy_path_substitution_cannot_redirect_sqlite(self):
        from server import capture
        legacy = self.root / ".logger-receipts.sqlite3"
        payload = self.payload | {"id": "7f11c0e5-eb06-4f9c-8c31-ab4e625ceabd"}
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("CREATE TABLE receipts (id TEXT PRIMARY KEY, path TEXT, fingerprint TEXT)")
            db.execute("INSERT INTO receipts VALUES (?, NULL, NULL)", (payload["id"],))
        target = self.root / "victim"
        target.write_bytes(b"untouched")
        connect = sqlite3.connect
        def swap(path, *args, **kwargs):
            if kwargs.get("uri"):
                legacy.rename(self.root / "held-legacy")
                legacy.symlink_to(target)
                Path(str(legacy) + "-journal").symlink_to(target)
            return connect(path, *args, **kwargs)
        with patch("server.sqlite3.connect", side_effect=swap), self.assertRaisesRegex(ValueError, "interrupted"):
            capture(self.root, payload, self.now)
        self.assertEqual(target.read_bytes(), b"untouched")
        self.assertEqual(list((self.root / "Logs").iterdir()), [])

    def test_legacy_fingerprints_and_reservations_survive_import(self):
        from server import capture
        legacy = self.root / ".logger-receipts.sqlite3"
        payload = self.payload | {"id": "7f11c0e5-eb06-4f9c-8c31-ab4e625ceabd"}
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        pending = "555eb6f4-806e-48c0-b501-ab3382f61ab8"
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("CREATE TABLE receipts (id TEXT PRIMARY KEY, path TEXT, fingerprint TEXT)")
            db.execute("INSERT INTO receipts VALUES (?, ?, ?)", (payload["id"], "Logs/saved.md", fingerprint))
            db.execute("INSERT INTO receipts VALUES (?, NULL, NULL)", (pending,))
        original = legacy.read_bytes()
        self.assertEqual(capture(self.root, payload, self.now), "Logs/saved.md")
        with self.assertRaisesRegex(ValueError, "different capture"):
            capture(self.root, payload | {"text": "changed"}, self.now)
        with self.assertRaisesRegex(ValueError, "interrupted"):
            capture(self.root, payload | {"id": pending}, self.now)
        self.assertEqual(legacy.read_bytes(), original)
        legacy.unlink()
        self.assertEqual(capture(self.root, payload, self.now), "Logs/saved.md")
        self.assertEqual(list((self.root / "Logs").iterdir()), [])

    def test_private_receipt_main_and_sidecar_links_are_rejected(self):
        from server import receipt_database
        private = self.receipt_path.parent
        private.mkdir(mode=0o700)
        for suffix in ("", "-journal", "-wal", "-shm"):
            for hardlink in (False, True):
                link = private / (self.receipt_path.name + suffix)
                if hardlink:
                    os.link(self.template, link)
                else:
                    link.symlink_to(self.template)
                with self.subTest(suffix=suffix, hardlink=hardlink), self.assertRaises(ValueError):
                    with receipt_database(self.root):
                        pass
                link.unlink()

    def test_legacy_sidecars_and_unsafe_private_storage_fail_closed(self):
        from server import receipt_database
        legacy = self.root / ".logger-receipts.sqlite3"
        legacy.touch()
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(legacy) + suffix)
            sidecar.symlink_to(self.template)
            with self.subTest(suffix=suffix), self.assertRaises((ValueError, OSError)):
                with receipt_database(self.root):
                    pass
            sidecar.unlink()
        legacy.unlink()
        private = self.receipt_path.parent
        private.mkdir(exist_ok=True)
        private.chmod(0o777)
        with self.assertRaises(ValueError):
            with receipt_database(self.root):
                pass

    def test_receipt_parent_rejects_shared_groups_and_acl_writers(self):
        from server import trusted_receipt_parent
        self.root.chmod(0o770)
        for target, result in [("server.grp.getgrgid", SimpleNamespace(gr_mem=["another-user"])),
                               ("server.os.listxattr", ["system.posix_acl_access"])]:
            with self.subTest(target=target), patch(target, return_value=result), self.assertRaises(ValueError):
                with trusted_receipt_parent(self.root):
                    pass

    def test_legacy_binding_and_v2_vault_are_not_silently_retargeted(self):
        code, _ = self.request("POST", "/api/capture", self.payload, binding="/previous/configured/vault")
        self.assertEqual(code, 400)
        for vault in [None, "", "relative"]:
            payload = self.payload | dict(version=2, capturedAt="2026-11-17T23:05:06.007-08:00", vault=vault)
            self.assertEqual(self.request("POST", "/api/capture", payload)[0], 400)
        self.assertEqual(list((self.root / "Logs").iterdir()), [])
