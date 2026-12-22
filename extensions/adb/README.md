# ADB compatibility MCP (local host)

Android MCP's regular on-device tools retain their existing grants and handoff controls.
ADB is a separate opt-in local stdio server for device-owner/developer workflows. It
uses the actual installed platform-tools client, so its device-command support follows
that ADB version rather than duplicating Android internals or impersonating shell.

1. Install Android platform-tools, enable debugging on your own device and authorize the
   computer using Android's normal USB or wireless debugging flow.
2. Check adb devices -l and copy the exact device serial.
3. Start a trusted local MCP client with this server and args:
   python3 extensions/adb/server.py --serial YOUR_SERIAL

Tools:
- adb_devices: inventory of the local server.
- adb_command: native device command (arguments are an array, not a host shell string).
- adb_host_command: available only with --host-management, for explicitly authorized
  host/device-management workflows such as pairing and server controls.

Example arguments for adb_command:

    {"args":["shell","getprop","ro.build.version.release"]}
    {"args":["install","-r","/absolute/path/to/verified.apk"],"timeoutSeconds":180}
    {"args":["install-multiple","-r","base.apk","split.apk"],"timeoutSeconds":180}
    {"args":["shell","dumpsys","battery"]}
    {"args":["exec-out","screencap","-p"],"encoding":"base64"}
    {"args":["pull","/sdcard/Download/test.txt","/local/path/test.txt"]}

The installer uses ADB's own authorized installation protocol; there is no Android MCP
approval dialog. Android/OEM policies, package signature, user restrictions and
debugging authorization still apply. A real nonzero exit or timeout is not success.
Use explicit trusted paths and verify APK identity and digest before calling ADB.
The local MCP owner must trust its client: ADB can perform powerful operations on
the selected device, and push/pull/install use local files. Never expose this stdio
server as an unauthenticated remote endpoint or route it through ordinary app grants.
Short commands return up to 256 KiB per stream, time out after 60 s by default
(1–300 s configurable), and have no stdin. Long-running or interactive commands use
the following job tools; use native output files for large persistent captures:

- adb_job_start: args, optional scope (device by default), timeoutSeconds (1–3600).
- adb_job_read: jobId, stdoutOffset and stderrOffset, starting at zero; follow each
  nextOffset. Output is base64 and capped per chunk; dropped reports bytes lost if
  the reader falls behind the 1 MiB per-stream ring. ExitCode and eof are distinct.
- adb_job_write: queue base64 stdin bytes (up to 16 KiB), or close with close=true.
  Queued does not guarantee that the remote program has consumed the bytes.
- adb_job_cancel: terminate the host adb process.
- adb_job_forget: release completed job buffers. Max four jobs per session.

Example: start with {"args":["logcat","-v","threadtime"],"timeoutSeconds":600};
poll with the returned jobId and byte offsets. For a shell, use ["shell","-T"] or
["shell","-tt"] if the device supports remote PTY allocation. The MCP pipe protocol
does not emulate a graphical terminal or pass host terminal resize events.
Device operations can continue after a host timeout; verify before retrying.
Host-management is disabled by default.
