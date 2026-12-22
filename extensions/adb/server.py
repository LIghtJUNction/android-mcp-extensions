#!/usr/bin/env python3
"""Local, opt-in MCP transport for the installed Android platform-tools client.

No pairing, permission grants, remote listener or device selection is automatic.
"""
import argparse
import base64
import json
import queue
import subprocess
import sys
import threading
import uuid

LIMIT = 256 * 1024
MAX_TIMEOUT = 300
MAX_JOBS = 4
JOB_LIMIT = 1024 * 1024
JOB_CHUNK = 256 * 1024
ARGS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["args"],
    "properties": {
        "args": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 256},
        "timeoutSeconds": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT},
        "encoding": {"enum": ["text", "base64"]},
    },
}


def run(argv, timeout, encoding):
    # Drain both streams even when clipped; no shell expansion, inherited stdin,
    # unbounded in-memory output, or auto retry of a partially completed write.
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        def drain(key, pipe):
            with pipe:
                while chunk := pipe.read(65536):
                    buf = streams[key]
                    room = LIMIT - len(buf)
                    buf.extend(chunk[:room])
                    if len(chunk) > room:
                        truncated[key] = True
        threads = [threading.Thread(target=drain, args=(key, getattr(proc, key)), daemon=True)
                   for key in streams]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
        for thread in threads:
            thread.join(timeout=2)
        # A child of adb may keep a descriptor alive after adb exits.
        # Report incomplete capture instead of hanging the MCP session.
        for key, thread in zip(streams, threads):
            if thread.is_alive():
                truncated[key] = True
    encode = (lambda data: base64.b64encode(data).decode("ascii")) if encoding == "base64" else (
        lambda data: data.decode("utf-8", errors="replace"))
    return {"exitCode": proc.returncode, "timedOut": timed_out, "encoding": encoding,
            "stdout": encode(streams["stdout"]), "stderr": encode(streams["stderr"]),
            "truncated": truncated}


class Job:
    """A bounded, pollable subprocess owned by the local stdio session."""
    def __init__(self, argv, timeout):
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.lock = threading.Lock()
        self.buffers = {"stdout": bytearray(), "stderr": bytearray()}
        self.offsets = {"stdout": 0, "stderr": 0}
        self.finished = {"stdout": False, "stderr": False}
        self.input = queue.Queue(maxsize=4)
        self.input_closed = False
        self.input_error = None
        self.timed_out = False
        self.cancelled = False
        self.timer = threading.Timer(timeout, self.expire)
        self.timer.daemon = True
        for key in self.buffers:
            threading.Thread(target=self.drain, args=(key,), daemon=True).start()
        threading.Thread(target=self.write_input, daemon=True).start()
        self.timer.start()
        threading.Thread(target=self.wait, daemon=True).start()

    def drain(self, key):
        with getattr(self.proc, key) as stream:
            while chunk := stream.read1(65536):
                with self.lock:
                    buf = self.buffers[key]
                    buf.extend(chunk)
                    if len(buf) > JOB_LIMIT:
                        drop = len(buf) - JOB_LIMIT
                        del buf[:drop]
                        self.offsets[key] += drop
        with self.lock:
            self.finished[key] = True

    def write_input(self):
        try:
            with self.proc.stdin as stream:
                while True:
                    try:
                        data = self.input.get(timeout=0.2)
                    except queue.Empty:
                        if self.proc.poll() is not None:
                            break
                        continue
                    if data is None:
                        break
                    stream.write(data)
                    stream.flush()
        except (OSError, ValueError) as exc:
            with self.lock:
                self.input_error = str(exc)

    def wait(self):
        self.proc.wait()
        self.timer.cancel()

    def expire(self):
        if self.proc.poll() is None:
            self.timed_out = True
            self.stop(False)

    def stop(self, user=True):
        if self.proc.poll() is None:
            if user:
                self.cancelled = True
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass

    def write(self, data, close):
        with self.lock:
            if self.input_closed or self.proc.poll() is not None or self.input_error:
                raise ValueError("stdin is closed")
            if close and data:
                raise ValueError("close and data must be separate operations")
            try:
                self.input.put_nowait(None if close else data)
            except queue.Full:
                raise ValueError("stdin queue full; poll job and retry")
            self.input_closed = close
        return {"queued": True, "closed": close}

    def read(self, stdout_offset, stderr_offset):
        result = {"exitCode": self.proc.poll(), "timedOut": self.timed_out,
                  "cancelled": self.cancelled, "inputError": self.input_error, "encoding": "base64"}
        with self.lock:
            for key, requested in (("stdout", stdout_offset), ("stderr", stderr_offset)):
                start = self.offsets[key]
                end = start + len(self.buffers[key])
                if requested > end:
                    raise ValueError(f"{key} offset beyond current output")
                offset = max(requested, start)
                chunk = self.buffers[key][offset-start:offset-start+JOB_CHUNK]
                result[key] = {"base64": base64.b64encode(chunk).decode("ascii"),
                               "nextOffset": offset + len(chunk),
                               "dropped": max(0, start-requested),
                               "eof": self.finished[key] and offset + len(chunk) == end}
        return result


class Bridge:
    def __init__(self, adb, serial, host_management=False):
        self.adb, self.serial, self.host_management = adb, serial, host_management
        self.jobs = {}

    def tools(self):
        result = [
            {"name": "adb_devices", "description": "List devices known to the local adb server; never connects or pairs.",
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "adb_command", "description":
             "Run native adb command on the locally selected and already authorized device. "
             "Provide command and arguments, excluding adb and global device-selector options. "
             "Supports shell, exec-out, install, install-multiple, uninstall, push, pull, logcat, "
             "forward/reverse, bugreport, reboot and other commands supported by the installed adb version. "
             "For binary output select base64; for large outputs use native pull or output files.",
             "inputSchema": ARGS_SCHEMA},
        ]
        result.extend([
            {"name": "adb_job_start", "description": "Start a long-running ADB command without blocking MCP. "
             "Poll output and completion using adb_job_read; use adb_job_write for stdin and adb_job_cancel to stop.",
             "inputSchema": {"type": "object", "required": ["args"], "additionalProperties": False,
               "properties": {"args": ARGS_SCHEMA["properties"]["args"], "scope": {"enum": ["device", "host"]},
                              "timeoutSeconds": {"type": "integer", "minimum": 1, "maximum": 3600}}}},
            {"name": "adb_job_read", "description": "Read bounded stdout/stderr chunks in base64 using byte offsets.",
             "inputSchema": {"type": "object", "required": ["jobId"], "additionalProperties": False,
                "properties": {"jobId": {"type": "string"}, "stdoutOffset": {"type": "integer", "minimum": 0},
                               "stderrOffset": {"type": "integer", "minimum": 0}}}},
            {"name": "adb_job_write", "description": "Queue base64 stdin data (at most 16 KiB) or close stdin.",
             "inputSchema": {"type": "object", "required": ["jobId"], "additionalProperties": False,
                "properties": {"jobId": {"type": "string"}, "base64": {"type": "string"}, "close": {"type": "boolean"}}}},
            {"name": "adb_job_cancel", "description": "Cancel the host adb process; verify if a remote action already ran.",
             "inputSchema": {"type": "object", "required": ["jobId"], "additionalProperties": False,
                "properties": {"jobId": {"type": "string"}}}},
            {"name": "adb_job_forget", "description": "Release a completed job and its buffered output.",
             "inputSchema": {"type": "object", "required": ["jobId"], "additionalProperties": False,
                "properties": {"jobId": {"type": "string"}}}},
        ])
        if self.host_management:
            result.append({"name": "adb_host_command",
                "description": "Explicitly enabled local host-management mode: pass native adb global options "
                               "and commands exactly, including pairing, device selection and server control. "
                               "Android's own authentication and pairing restrictions still apply.",
                "inputSchema": ARGS_SCHEMA})
        return result

    def call(self, name, params):
        if not isinstance(params, dict):
            raise ValueError("arguments must be an object")
        if name == "adb_devices":
            if params:
                raise ValueError("no arguments expected")
            return run([self.adb, "devices", "-l"], 15, "text")
        if isinstance(name, str) and name.startswith("adb_job_"):
            return self.job_call(name, params)
        if name not in ("adb_command", "adb_host_command"):
            raise ValueError("unknown tool")
        if name == "adb_host_command" and not self.host_management:
            raise ValueError("host management disabled")
        if set(params) - set(ARGS_SCHEMA["properties"]):
            raise ValueError("unknown argument")
        args = params.get("args")
        timeout = params.get("timeoutSeconds", 60)
        encoding = params.get("encoding", "text")
        if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT or encoding not in ("text", "base64"):
            raise ValueError("invalid timeout or encoding")
        return run(self.argv(name, args), timeout, encoding)

    def argv(self, name, args):
        if (not isinstance(args, list) or not 1 <= len(args) <= 256 or
                any(not isinstance(a, str) or "\x00" in a or len(a) > 32768 for a in args)
                or sum(len(a) for a in args) > 131072):
            raise ValueError("invalid args")
        if name == "adb_command":
            # ADB parses global selectors before the command. A fixed serial is
            # mandatory; host-only operations are exposed only by the other tool.
            if args[0].startswith("-") or not args[0]:
                raise ValueError("expected adb command, not global options")
            if args[0] in {"connect", "disconnect", "pair", "mdns", "start-server", "kill-server",
                           "server", "nodaemon", "host-features", "devices", "version", "help",
                           "keygen", "attach", "detach", "track-devices", "server-status"}:
                raise ValueError("use explicitly enabled host-management tool")
            argv = [self.adb, "-s", self.serial, *args]
        elif name == "adb_host_command" and self.host_management:
            argv = [self.adb, *args]
        else:
            raise ValueError("host management disabled")
        return argv

    def job_call(self, name, params):
        if name == "adb_job_start":
            if set(params)-{"args", "scope", "timeoutSeconds"}:
                raise ValueError("unknown argument")
            if len(self.jobs) >= MAX_JOBS:
                raise ValueError("job limit reached; forget completed jobs")
            scope = params.get("scope", "device")
            if scope not in ("device", "host"):
                raise ValueError("invalid job scope")
            timeout = params.get("timeoutSeconds", 300)
            if type(timeout) is not int or not 1 <= timeout <= 3600:
                raise ValueError("invalid job timeout")
            argv = self.argv("adb_command" if scope == "device" else "adb_host_command", params.get("args"))
            job_id = uuid.uuid4().hex
            self.jobs[job_id] = Job(argv, timeout)
            return {"jobId": job_id, "state": "started"}
        job_id = params.get("jobId")
        if not isinstance(job_id, str) or job_id not in self.jobs:
            raise ValueError("unknown jobId")
        job = self.jobs[job_id]
        if name == "adb_job_read":
            if set(params)-{"jobId", "stdoutOffset", "stderrOffset"}:
                raise ValueError("unknown argument")
            offsets = [params.get(n, 0) for n in ("stdoutOffset", "stderrOffset")]
            if any(type(n) is not int or n < 0 for n in offsets):
                raise ValueError("invalid offsets")
            return job.read(*offsets)
        if name == "adb_job_write":
            if set(params)-{"jobId", "base64", "close"}:
                raise ValueError("unknown argument")
            data = params.get("base64", "")
            close = params.get("close", False)
            if not isinstance(data, str) or len(data) > 22000 or type(close) is not bool:
                raise ValueError("invalid stdin")
            data = base64.b64decode(data, validate=True)
            if len(data) > 16384 or (not data and not close):
                raise ValueError("send at most 16 KiB or close stdin")
            return job.write(data, close)
        if set(params) != {"jobId"}:
            raise ValueError("unknown argument")
        if name == "adb_job_cancel":
            job.stop()
            return {"jobId": job_id, "state": "cancel_requested"}
        if name == "adb_job_forget":
            if job.proc.poll() is None:
                raise ValueError("job still running")
            del self.jobs[job_id]
            return {"jobId": job_id, "state": "forgotten"}
        raise ValueError("unknown tool")

    def close(self):
        for job in self.jobs.values():
            job.stop()
        self.jobs.clear()


def handle(bridge, request):
    method = request.get("method")
    p = request.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": "android-mcp-adb", "version": "1.0.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": bridge.tools()}
    if method == "tools/call":
        try:
            value = bridge.call(p.get("name"), p.get("arguments", {}))
            return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                    "isError": value.get("exitCode") not in (None, 0) or value.get("timedOut", False)}
        except (ValueError, OSError) as error:
            return {"content": [{"type": "text", "text": str(error)}], "isError": True}
    raise ValueError("unsupported method")


def serve(bridge, stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        request = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError("invalid JSON-RPC request")
            if "id" not in request:
                continue  # MCP initialized and other notifications do not get responses
            resp = {"jsonrpc": "2.0", "id": request["id"], "result": handle(bridge, request)}
        except (ValueError, TypeError, AttributeError) as exc:
            resp = {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None,
                    "error": {"code": -32600, "message": str(exc)}}
        print(json.dumps(resp, ensure_ascii=False), file=stdout, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb", help="Local platform-tools executable")
    parser.add_argument("--serial", required=True, help="Exact authorized device serial from adb devices")
    parser.add_argument("--host-management", action="store_true",
                        help="Also expose unscoped host adb commands; local trusted clients only")
    opts = parser.parse_args()
    if not opts.serial or opts.serial.startswith("-") or any(ch.isspace() for ch in opts.serial):
        parser.error("use one explicit adb device serial")
    bridge = Bridge(opts.adb, opts.serial, opts.host_management)
    try:
        serve(bridge)
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
