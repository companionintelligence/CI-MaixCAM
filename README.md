<h1 align="center">Companion Capture for MaixCAM</h1>

<p align="center"><strong>A comprehensive life-logging application for the Sipeed MaixCAM device using the MaixPy framework.</strong></p>

[![release](https://img.shields.io/badge/release-not%20published-757575?style=flat-square)](https://github.com/companionintelligence/CI-MaixCAM/releases)
[![platform](https://img.shields.io/badge/platform-MaixCAM%20%C2%B7%20MaixCAM-Pro-0a6358?style=flat-square)](https://github.com/companionintelligence/CI-MaixCAM)
[![License](https://img.shields.io/badge/license-PolyForm%20NC%201.0-0a6358?style=flat-square)](LICENSE.md)
[![Discord](https://img.shields.io/badge/chat-Discord-5865F2?style=flat-square&logo=discord&logoColor=white)](https://discord.com/invite/yQp9hwpzAa)

<p align="center"><a href="#documentation">Documentation</a> · <a href="https://docs.ci.computer/docs/reference/open-source-systems">Systems map</a></p>

<p align="center">
  <a href="#documentation"><img src="https://img.shields.io/badge/Device%20setup-Device%20setup-0a6358?style=for-the-badge&logo=github&logoColor=white" alt="Device setup" height="30"></a>
</p>

https://wiki.sipeed.com/hardware/en/maixcam/index.html

This app targets **MaixPy v4** (the current, [MaixCDK](https://github.com/sipeed/MaixCDK)-based
SDK generation for MaixCAM/MaixCAM-Pro - not the older K210/`maixpy3` line). Update
device firmware via the MaixVision IDE or the [MaixPy releases page](https://github.com/sipeed/MaixPy/releases);
`maix` ships with that firmware and is not a pip package. See
[`maix.sys`](https://wiki.sipeed.com/maixpy/api/maix/sys.html) and
[`maix.network.wifi`](https://wiki.sipeed.com/maixpy/api/maix/network/wifi.html)
for the device-identity and Wi-Fi APIs this app builds on.


## Features

| Feature | What it provides |
|---|---|
| **Camera perception** | Run independent MaixPy detector modules against MaixCAM frames. |
| **Unified event records** | Normalize detector output and save session JSON locally. |
| **Optional Memory sync** | Queue session uploads and retry when Wi-Fi returns. |


## Project Overview

This application detects and records objects, people, places, things, and events through continuous AI-powered analysis, outputting all results in JSON format for local storage and remote synchronization.

## Connecting to CI-Server

Each ended capture session is queued for upload to your
[CI-Server](https://github.com/companionintelligence/CI-Server) instance's `/v1` ingest
plane (the same capture-event pipeline CI-Capture, the desktop agent, uses). Point a
device at a server by setting, in its config file (`/sd/companion_config.json`):

- `network.endpoint_url` - your CI-Server's base URL, e.g. `https://companion.example.com`
  (no path suffix - the app appends `/v1/events` etc. itself)
- `network.api_key` - a CI-Server API key with `capture` write scope for this device
- `network.upload_enabled` - `true` to turn syncing on

Uploads are skipped while Wi-Fi is disconnected and retried with backoff. Pending
session files are recovered on restart and remain on the SD card until every
event is acknowledged as ingested or duplicate. Monitor free SD card space
while a device is offline for long periods. See
[`docs/ci-server-api.md`](docs/ci-server-api.md) for the wire format.

## AI detection

Object classification, face recognition + emotion, object tracking &
counting, OCR, hand landmarks + gesture, human pose classification, and
audio recording / voice recognition are all implemented against the real
`maix.nn`/`maix.audio` APIs under [`src/ai/`](src/ai/) - see
[`docs/architecture.md`](docs/architecture.md) for the module map and the
unified event schema they all share, and
[`docs/research-notes.md`](docs/research-notes.md) for how other
MaixCAM/MaixPy projects handle running several NN models on one device.

## Packaging and releasing

`scripts/package_app.py` builds the app zip. It needs Python 3.10 or newer, and git in a checkout:

```bash
python3 scripts/package_app.py   # writes dist/companion-capture-maixcam-<version>.zip
```

The zip holds `src/` and `LICENSE.md` under `ci.companion_capture/`, the layout MaixCDK's
`maixtool release` writes. The script stops unless `src/app.yaml`, `app.version` in
`src/utils/config.py`, the header of `src/main.py` and the newest release heading in
`CHANGELOG.md` give the same version. It also stops on an import that neither the package, the
standard library, the firmware's `maix` module nor `requirements.txt` provides.

The zip gets published, so a stray config or log under `src/` stops the script: in a git checkout
every file there must be tracked, and in a copy without git only `.py` files and `app.yaml` may be
there. Hidden files, `src/dist/` and bytecode are left out either way.

Both GitHub workflows are started by hand (Actions tab, or `gh workflow run`):

| Workflow | What it does |
|---|---|
| CI | Compiles every Python file, runs the tests and uploads the app zip. |
| Release, "dry run" ticked (default) | Runs the same checks for the version you type, then uploads the zip and its release notes. |
| Release, "dry run" unticked, on `main` only | Also creates a **draft** GitHub pre-release `vX.Y.Z` with the zip attached. It refuses a version whose tag or release already exists. |

There are no secrets to add: the draft uses the run's own `GITHUB_TOKEN`, and the package is not
signed. Publishing the draft and uploading to MaixHub stay manual. Install the zip on a device
before publishing: its files sit in the app folder, while the hand-built 1.2.0 zip kept them at
the root. The release stays a pre-release unless you untick that when publishing.

## Documentation

- [`docs/user-guide.md`](docs/user-guide.md) - setup and day-to-day use
- [`docs/architecture.md`](docs/architecture.md) - code structure, data flow, event schema
- [`docs/configuration.md`](docs/configuration.md) - every `companion_config.json` field
- [`docs/ci-server-api.md`](docs/ci-server-api.md) - the CI-Server wire format
- [`docs/troubleshooting.md`](docs/troubleshooting.md) - common issues
- [`docs/deployment.md`](docs/deployment.md) - deployment checklist, monitoring, backup/recovery
- [`docs/research-notes.md`](docs/research-notes.md) - findings from other MaixCAM/MaixPy projects
- [`docs/scan-to-provision.md`](docs/scan-to-provision.md) - a QR-based device-enrolment design (not yet built)
- [`CHANGELOG.md`](CHANGELOG.md) - release notes

<!-- companion-hub-readme-deep-review -->


## How it fits together

MaixPy runs detectors on device frames, records normalized session events locally and sends queued uploads to the configured Memory API when networking is enabled.

```mermaid
flowchart LR
  Camera[MaixCAM camera] --> Detectors[MaixPy detector modules]
  Detectors --> Events[Normalized JSON events]
  Events --> Session[Local session log and queue]
  Session -->|optional Wi-Fi sync| Memory[Companion Memory ingest]
```

## Device compatibility and event flow

| Area | Supported/documented path |
|---|---|
| Device | MaixCAM and MaixCAM-Pro |
| Runtime | MaixPy v4 firmware with the MaixCDK-based SDK |
| Firmware provisioning | MaixVision or the MaixPy device releases; firmware is not installed with `pip` |
| Configuration | `/sd/companion_config.json` on the device |
| Server sync | Optional, authenticated CI-Server event upload; uploads ended sessions and retries when offline |

```mermaid
flowchart LR
  Camera[Camera and device sensors] --> AI[On-device AI modules]
  AI --> Session[Local session/event data]
  Session --> Gate{Upload enabled?}
  Gate -->|No| Local[Keep data on device]
  Gate -->|Yes| Queue[Queue ended session]
  Queue --> API[Authenticated CI-Server API]
  API -->|confirmed| Done[Mark session synced]
  API -->|offline/error| Retry[Retry with backoff]
```

The scan-to-provision workflow is a design proposal, not an implemented setup path. See the configuration and troubleshooting guides before changing network or upload settings.

