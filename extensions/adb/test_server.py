import io
import json
import sys
import time
import base64
import unittest
from unittest.mock import patch

from server import Bridge, Job, run, serve, LIMIT, JOB_LIMIT


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge("adb", "phone-1")

    def test_fixed_serial_and_argument_boundaries(self):
        with patch("server.run", return_value={"exitCode": 0, "timedOut": False}) as execute:
            self.bridge.call("adb_command", {"args": ["shell", "echo", "a b; x"]})
            execute.assert_called_once_with(["adb", "-s", "phone-1", "shell", "echo", "a b; x"], 60, "text")
        for args in (["-s", "other", "shell"], ["pair", "host"], ["kill-server"], [], ["shell", 1]):
            with self.assertRaises(ValueError):
                self.bridge.call("adb_command", {"args": args})
        with self.assertRaises(ValueError):
            self.bridge.call("adb_host_command", {"args": ["devices"]})

    def test_explicit_host_management(self):
        with patch("server.run") as execute:
            bridge = Bridge("adb", "phone-1", True)
            bridge.call("adb_host_command", {"args": ["devices", "-l"]})
            execute.assert_called_once_with(["adb", "devices", "-l"], 60, "text")
        self.assertEqual(len(self.bridge.tools()), 7)
        self.assertEqual(len(bridge.tools()), 8)

    def test_bounded_binary_and_nonzero(self):
        result = run([sys.executable, "-c",
                      "import sys; sys.stdout.buffer.write(b'x' * 300000); sys.stderr.write('failed'); sys.exit(7)"],
                     10, "base64")
        self.assertEqual(result["exitCode"], 7)
        self.assertTrue(result["truncated"]["stdout"])
        self.assertEqual(len(__import__("base64").b64decode(result["stdout"])), LIMIT)
        self.assertEqual(__import__("base64").b64decode(result["stderr"]), b"failed")

    def test_timeout(self):
        result = run([sys.executable, "-c", "import time; time.sleep(3)"], 1, "text")
        self.assertTrue(result["timedOut"])

    def test_stream_and_stdin(self):
        job = Job([sys.executable, "-u", "-c",
                   "import sys; print('ready'); print(sys.stdin.readline().strip().upper())"], 10)
        try:
            job.write(b"ping\n", False)
            job.write(b"", True)
            for _ in range(100):
                result = job.read(0, 0)
                if result["exitCode"] is not None and result["stdout"]["eof"]:
                    break
                time.sleep(0.02)
            self.assertEqual(result["exitCode"], 0)
            self.assertEqual(base64.b64decode(result["stdout"]["base64"]).splitlines(), [b"ready", b"PING"])
        finally:
            job.stop()

    def test_job_scope(self):
        with patch("server.Job") as job:
            self.bridge.call("adb_job_start", {"args": ["logcat"]})
            job.assert_called_once_with(["adb", "-s", "phone-1", "logcat"], 300)
        with self.assertRaises(ValueError):
            self.bridge.call("adb_job_start", {"args": ["devices"], "scope": "host"})
        with self.assertRaises(ValueError):
            self.bridge.call("adb_job_start", {"args": ["shell", "bad"+chr(0)]})

    def test_job_ring_and_cancel(self):
        job = Job([sys.executable, "-u", "-c",
                   "import sys,time; sys.stdout.buffer.write(b'x'*1200000); sys.stdout.flush(); time.sleep(30)"], 10)
        try:
            for _ in range(100):
                result = job.read(0, 0)
                if result["stdout"]["dropped"] > 0:
                    break
                time.sleep(0.02)
            self.assertGreater(result["stdout"]["dropped"], 0)
            self.assertLessEqual(len(job.buffers["stdout"]), JOB_LIMIT)
            next_result = job.read(result["stdout"]["nextOffset"], 0)
            self.assertGreater(next_result["stdout"]["nextOffset"], result["stdout"]["nextOffset"])
            job.stop()
            job.proc.wait(timeout=5)
            self.assertTrue(job.read(0, 0)["cancelled"])
        finally:
            job.stop()

    def test_mcp(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "adb_command", "arguments": {"args": ["-s", "other"]}}},
        ]
        dst = io.StringIO()
        serve(self.bridge, io.StringIO("\n".join(map(json.dumps, messages))), dst)
        out = list(map(json.loads, dst.getvalue().splitlines()))
        self.assertEqual([x["id"] for x in out], [1, 2, 3])
        self.assertEqual(len(out[1]["result"]["tools"]), 7)
        self.assertTrue(out[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
