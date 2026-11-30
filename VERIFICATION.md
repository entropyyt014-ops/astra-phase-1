# Phase 1 verification

The build ran in a Linux x86_64 workspace with Python 3.12.14. Android acceptance and NVIDIA account checks are listed separately.

| Check | Result | Observed |
| --- | --- | --- |
| Setup and doctor scripts | PASS | Idempotent setup, private storage, system CA loading and loopback checks. |
| `python -m unittest discover -s tests -v` | PASS | 45 tests, zero failures. |
| Real localhost fixture | PASS | Launched using `scripts/run.sh --fixture` at the exact loopback address. One-time sign-in, job receipt, duplicate request ID, worker result, source evidence and history worked through HTTP. |
| Chromium browser | PASS | Desktop 1440×960, phone 360×640 and tablet landscape 1152×720. Verified typed submission, source confirmation, synthetic citation and evidence, refresh recovery, history export and deletion, and responsive layout. |
| Live consent in Chromium | PASS | The live UI disclosed the NVIDIA transfer and blocked submission until consent. No provider call was made. |
| Direct official HTTPS fetch | BLOCKED | The app tried both canonical Python sources. Each failed safely with `source_dns_timeout` after about 5 seconds and had no HTTP response. The workspace’s separate shell reference check reached the canonical pages through its proxy. The app uses a direct, checked transport. |
| Live without a key | PASS | The actual CLI refused live startup and returned `missing_key` for a synthetic probe. |
| NVIDIA response handling | PASS, mocked | Both exact model IDs covered with success, invalid or empty completion, 401, 403, 404, 429 with Retry-After, timeout, redirect and 5xx. Checks cover omission of key material, reasoning fields and invalid citations. |
| Android helper build | PASS, build only | Gradle 8.9 `:app:assembleDebug` passed with JDK 17 and Android API 35. Android Build Tools verified the debug APK’s signature and microphone-only manifest. The handoff includes the optional source. |
| ARM64 Termux startup and Chrome on tablet | NOT RUN | Requires the owner’s tablet. |
| Offline speech input and spoken output | NOT RUN | Requires installed device speech services and airplane-mode testing. |
| NVIDIA account access, quota and cited answer | NOT RUN | Requires the owner’s key entered locally and a working direct connection. |

The unit suite also exercised concurrent SQLite claims and deduplication, queue bounds, restart recovery, cancel-before-send, late-result protection, snapshot export and history deletion. Network boundary tests covered off-allowlist targets, private and mapped addresses, redirects, response bounds, HTML handling and hostile source text. Local HTTP tests covered Host, Origin, CSRF, one-time bootstrap and request bounds.

The next acceptance task is to run [the tablet smoke test](TABLET_SMOKE_TEST.md), then compare the two live models only if both probes succeed.
