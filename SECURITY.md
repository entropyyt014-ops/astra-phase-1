# Security and data handling

Astra binds to `127.0.0.1:8765` and validates the exact HTTP Host. Mutations require the exact Origin, a same-site HttpOnly cookie, and a separate CSRF value after a one-time bootstrap. The bootstrap token is printed only to the owner’s terminal and placed in the opened URL’s fragment. HTTP data is served with no-store, no-referrer, restrictive CSP and framing policies. The server declines cross-origin API access, bounds request headers and bodies, and limits connections and their duration.

This is a private loopback service for one owner. Keep the Termux console and browser profile private. The cookie authenticates the browser for the current server process. Stop Astra with Ctrl+C when finished.

## Network and model

Live sourcing permits an exact, compiled set of HTTPS hosts and paths. Results come from one direct GET with verified TLS. DNS results are checked, connections use a previously checked address, and TLS still verifies the official host. Redirects and compressed or unsupported responses are rejected. The output uses bounded plain-text excerpts. Cite links use app-assigned source IDs validated for the captured source. The model has no executable tools or ability to pick the next URL.

The browser builds evidence and model output with text nodes. The model prompt treats page excerpts as untrusted data. A cited answer can still make mistakes. The visible capture lets the owner compare the answer with the source. The model adapter sends the confirmed question and bounded excerpt to the pinned NVIDIA chat completions endpoint. The API key comes from the backend launch environment. Explicit model calls and probes each use one request without automatic retries or failover.

## Local data

By default Astra stores history in `~/.local/state/astra-phase1` in Termux’s private storage. `ASTRA_DATA_DIR` can select a different private directory. Astra checks ownership and Unix permissions and uses an exclusive lock. The SQLite files are private to the Termux user. Logs contain lifecycle and source provenance and omit full questions, model responses, and credentials.

The browser can export history to a local JSON file. That download has its own retention and permissions. Delete requires confirmation and removes saved jobs from the app database when no jobs are active. SQLite settings reduce residual history, but filesystem recovery, backups, and prior downloads remain outside that action. Canceled requests that already reached the provider may still finish upstream or count against a quota. An interrupted job must be manually retried.

The web app has no microphone capture. The optional Android helper requests foreground microphone access and talks to the device’s on-device recognizer, if present. Reviewed text is transferred explicitly through the Android clipboard. Clipboard contents are managed by Android.
