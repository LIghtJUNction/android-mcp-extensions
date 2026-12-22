# Android MCP Extensions

Two standalone companion tools for Android MCP. Both use existing device-owner authorization and require Python 3.

- [ADB compatibility MCP](extensions/adb/README.md): local stdio bridge to the Android platform-tools already installed on your computer. Use Android’s normal debugging authorization and select an exact device serial. Host-management commands are off by default. Do not expose the bridge as a public service.
- [Automation scheduler client](extensions/automation/README.md): a loopback client for an existing, authorized Android MCP installation. It previews due rules by default. Execution must be enabled explicitly and allowlisted by rule ID and exact revision. An [example rule](examples/automation/inspect.json) uses fictional labels.

This repository does not contain Android MCP Core, its built-in automation implementation, the Android display driver or APK signing materials. The scheduler, unlike the ADB bridge, requires an existing Core installation providing its local API.

## Verify

These unit tests use fixtures, not a real device:

```sh
python3 -B -m unittest discover -s extensions/adb -v
(cd extensions/automation && python3 -B -m unittest -v test_tick)
```

[MIT](LICENSE)
