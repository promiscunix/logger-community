import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from urllib.request import urlopen


class FirstRun(unittest.TestCase):
    def test_choose_folder(self):
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "My Notes"
            folder.mkdir()
            cmd = [sys.executable, "-B", "server.py", "--port", "0"]
            env = dict(os.environ, HOME=home, BROWSER="true %s")
            for invalid in ("", "   ", "missing-folder"):
                result = subprocess.run(cmd, input=invalid + "\n", text=True, env=env,
                                        capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 2)
            with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True) as proc:
                try:
                    proc.stdin.write(str(folder) + "\n")
                    proc.stdin.flush()
                    self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                    line = proc.stdout.readline()
                    self.assertIn("Logger at http://127.0.0.1:", line)
                    url = line.split("Logger at ")[1].split()[0]
                    with urlopen(url + "/api/context", timeout=5) as response:
                        self.assertEqual(json.load(response), {"vault": str(folder.resolve()), "chooser": False})
                finally:
                    proc.terminate()
