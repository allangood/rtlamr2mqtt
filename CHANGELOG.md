# CHANGELOG

### 2026.12.29

**Fixes**

- The add-on no longer exits when the MQTT broker isn't available at startup. In add-on mode it now starts right away, keeps reading meters, and asks the Supervisor for the broker before each connection attempt (retrying after 2, 5, 10, 20, then every 30s), so it no longer crashes when started while Mosquitto is stopped, restarting or not yet registered, e.g. during HA boot. Before, the Supervisor watchdog gave up after a few quick restarts and left the add-on stopped. Readings taken meanwhile are queued (up to 100) and published once the broker is back (#482, #485)
- `lastseen` is now the time a reading was received, not the time it was published, so readings sent after an MQTT outage keep their real time (#485)
- A reading that was being published when the MQTT connection dropped is no longer lost; it is sent first after the reconnect (#486)
- When the Supervisor reports a TLS broker, TLS is now actually used for the connection (#485)
- When the Supervisor MQTT lookup fails, the log now says why (e.g. `HTTPError: 400 ...`), and log lines written while loading the config get the usual `[time] LEVEL:` prefix (#483, #484)

**Dependencies**

- pyyaml 6.0.2 → 6.0.5 (#479), pytest-asyncio >= 1.5.0 (#476)

### 2026.11.8

**Fixes**

- Shutdown (SIGTERM/SIGINT) no longer waits up to 30s for rtl_tcp or rtlamr to finish starting, and no longer resets the USB device on its way out (#464)
- The add-on now gets 30s to stop instead of 10s (`timeout: 30`). Stopping rtlamr and then rtl_tcp can take ~21s in the worst case, and a kill partway through could leave the dongle claimed. Standalone Docker users: add `--stop-timeout 30` (or `stop_grace_period: 30s` in Compose), as the README now shows (#466)
- A `-p` in `custom_parameters.rtltcp` is now ignored with a warning: the local rtl_tcp port comes only from `rtltcp_host`, so rtl_tcp and rtlamr can't end up on different ports (#467)
- A negative `watchdog_timeout` is now rejected instead of restarting the receiver in a tight loop (#468)
- Stopping the add-on during a restart no longer logs a misleading "Failed to restart ..., shutting down" error (#469)
- With the mock `docker compose` setup, a watchdog restart no longer tries to reset a USB device that isn't there and exit (#465)

**Internal**

- `rtltcp_host` is parsed in one place (#470), the sleep-cycle wait is simpler (#471), and a flaky process test is fixed (#472)

### 2026.11.7

**New option**

- `general.watchdog_timeout`: restart rtl_tcp and rtlamr (resetting the USB dongle when local) after this many seconds without any decoded message, to recover receivers that keep running but stop decoding. Default `0` (disabled); set it well above your meters' longest quiet period, since with the default `-unique=true` rtlamr stays silent while readings don't change (#457)

**Fixes**

- Formatted readings no longer lose digits when the value is wider than `format`: `'####.##'` with `1234567` now gives `12345.67` instead of `1234.56`, which Home Assistant read as a meter reset and which corrupted long-term statistics (#452)
- rtl_tcp's output is now drained continuously. It was never read after startup, so a long-running instance could fill the pipe and block rtl_tcp, looking exactly like a stuck receiver. Stopping a process also no longer leaks a file descriptor (#453)
- rtl_tcp now exits cleanly instead of being SIGKILLed on every sleep cycle, recovery and shutdown. It ignores SIGTERM while a client session is being torn down (~5s after rtlamr disconnects), so SIGTERM is now re-sent during a longer grace period (#458)
- A local rtl_tcp now listens on the port given in `rtltcp_host` (e.g. `127.0.0.1:1235`); previously it always used 1234 and rtlamr could never connect (#460)
- Shutdown (SIGTERM/SIGINT) no longer waits for rtlamr to decode a message, or for the retry backoff (up to ~1 minute) to finish (#454, #456)
- The add-on now exits with a non-zero code after an unrecoverable error, so Docker's `restart: on-failure` policy and the Home Assistant watchdog restart it. Task errors are logged with a traceback (#455)
- The USB reset log line no longer always says "after rtlamr read timeout" (#459)

**Build and packaging**

- The Docker image builds rtl-sdr from the `v2.0.3` tag instead of git HEAD, so builds are reproducible (#461)
- The add-on no longer requests serial port (`uart`) access; the dongle only needs `usb` (#462)
- Dependency updates: dev: `pytest` >=9.2.0 (#450)

### 2026.10.15

- Recover from rtl_tcp stalls: when rtlamr exits after an `rcvr.read ... i/o timeout`, rtl_tcp is now stopped, the USB device reset, and rtl_tcp restarted and tickled before rtlamr comes back (#421 by Kevin David)
- Fixed a silent hang after a failed USB reset during that recovery. `reset_usb_device()` is now async and retries the device lookup briefly (the dongle can drop out of enumeration right after rtl_tcp is killed); if the device still isn't found, recovery aborts and the add-on shuts down cleanly instead of running a pipeline with no data (#439 by @dewbot6)
- `ManagedProcess.start_with_retry()` now awaits async `on_retry` callbacks (#439 by @dewbot6)
- The HA add-on now pulls the prebuilt `allangood/rtlamr2mqtt` image from Docker Hub instead of building it locally (#440 by @dewbot6)
- Dependency updates: `requests` 2.34.2, `aiomqtt` >=2.5.1; dev: `pytest` >=9.1.1, `pytest-asyncio` >=1.4.0; CI: `actions/checkout` v7, `actions/setup-python` v7

### 2026.5.9

- Fixed listen mode to actually listen for **all** protocols. rtlamr defaults to `scm` only when `-msgtype` is omitted, so listen mode was silently missing scm+, idm, netidm, r900, and r900bcd meters. Now passes `-msgtype=all` when no meters are configured

### 2026.5.3

- Added a 2-second delay between receiving `homeassistant/status = online` and re-publishing discovery payloads. HA fires `online` slightly before its discovery handler is fully ready, causing payloads to be silently dropped and entities to stay `unavailable` after a restart
- Periodic discovery re-publish now also publishes the `online` status afterwards, matching the connect and HA-restart paths

### 2026.5.1

- Added stuck-process diagnostics to `ManagedProcess`: rolling 20-line stdout buffer, `exit_code` and `recent_output` properties, and a dump of recent output on startup timeout, early exit during ready-wait, and runtime exit — failure logs now include what the process actually printed instead of a bare timeout message (failure modes proposed by [@crash0verride11](https://github.com/crash0verride11/rtlamr2mqtt/commit/f29ecc108971cf589b50c7454a933b98b5841a52))
- Capped the post-SIGKILL `wait()` at 5 seconds to prevent an indefinite hang when a process is stuck in kernel D-state on USB I/O (Synology-class issue) (proposed by [@crash0verride11](https://github.com/crash0verride11/rtlamr2mqtt/commit/f29ecc108971cf589b50c7454a933b98b5841a52))
- Made `tickle_rtl_tcp` async — replaces blocking `socket` + `time.sleep` calls with `asyncio.open_connection`, so the MQTT publisher and shutdown handler no longer stall during a tickle. Writer is closed in a `finally` so partial-write failures don't leak file descriptors (proposed by [@crash0verride11](https://github.com/crash0verride11/rtlamr2mqtt/commit/f29ecc108971cf589b50c7454a933b98b5841a52))
- When rtlamr exits, restart rtl_tcp first if it also died — closes a gap where rtlamr's restart attempts would all hit `connection refused` after a shared USB error took both processes down together (proposed by [@crash0verride11](https://github.com/crash0verride11/rtlamr2mqtt/commit/f29ecc108971cf589b50c7454a933b98b5841a52))
- Fixed rtlamr readiness check broken by upstream v0.9.5 slog migration — `ready_pattern` changed from `GainCount:` to `GainCount` to match both old (`GainCount: 29`) and new (`GainCount=29`) log formats, eliminating the 30s timeout-and-kill on every start (#404 by Adam Light)
- Pinned rtlamr to v0.9.5 in the Dockerfile (was `@latest`) to prevent future breakage from upstream changes (#404 by Adam Light)
- Updated mock `rtlamr` script and process-manager tests to match the slog output format (#404 by Adam Light)
- Added a water-leak-detection automation example to the README (utility_meter + derivative sensor for overnight and sustained-flow patterns) (#403 by @allangood)

### 2026.4.22

- Added **listen mode** (`general.listen_mode: true`) to discover meter IDs without connecting to MQTT; logs each new meter once per session (#399 by @allangood)
- Fixed invalid `meters?:` schema syntax — HA Supervisor only supports `?` on scalar types. Default options now use `meters: []` and an empty meters list in non-listen mode returns a clear error (#402 by @allangood)

### 2026.4.21

- Periodic HA discovery re-publish to recover from simultaneous broker/HA restarts (configurable via `mqtt.discovery_interval`, default 300s) (#397 by @allangood)
- Fixed `sw_version` in HA device discovery payload to reflect actual add-on version (#397 by @allangood)
- Fixed `device_class: none` in add-on schema — field is now optional; omit it instead of using `none` (#397 by @allangood)
- Fixed `unit_of_measurement` capitalisation for energy meters (`KWh` → `kWh`) (#397 by @allangood)
- Fixed publisher reconnect loop to handle `MqttError` wrapped in an `ExceptionGroup` by the inner `TaskGroup` — previously, an MQTT broker restart (e.g. Mosquitto upgrade) would crash the add-on instead of triggering a reconnect (#396 by @trionnis)

### 2026.3.26

- Major rewrite of the codebase to improve maintainability and performance assisted by AI agent (by @allangood)
- Using AsyncIO to deal with subprocess calls in a non-blocking way (by @allangood)
- Using Async MQTT and Paho v2 (by @allangood)
