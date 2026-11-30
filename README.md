# Astra · Phase 1

Astra is a single-user assistant for an Android tablet. Termux runs the app, one job worker, and SQLite. The browser lets you review a question, choose one approved official page, follow the job, and inspect a cited answer. Start with the synthetic fixture. Live jobs require your NVIDIA API key and an internet connection.

## Start in Termux

Use a working Termux install from its official installation guidance. Keep Termux and any Termux plug-ins from the same distribution source. [Termux installation](https://github.com/termux/termux-app#installation)

Clone the public repository into Termux’s private home and start fixture mode.

```bash
pkg update
pkg install python git
cd "$HOME"
git clone https://github.com/entropyyt014-ops/astra-phase-1.git astra
cd "$HOME/astra"
bash scripts/setup-termux.sh
bash scripts/doctor.sh
bash scripts/run.sh --fixture
```

If you have the ZIP handoff instead, put it in Android Downloads, install `unzip` with `pkg install unzip`, and run `termux-setup-storage`. From your Termux home, run `unzip "$HOME/storage/downloads/astra-phase-1.zip"` in place of the clone command.

Open the one-time link printed by Termux in Chrome on the same tablet. It begins with `http://127.0.0.1:8765/#token=`. The plain loopback address works after sign-in. Astra removes the token from the address bar and uses a session cookie for refreshes. If the browser loses that cookie, restart Astra to get a new link. Keep the link private.

The fixture uses a bundled sample and has no external dependencies. Ask **What changed about free threading in Python 3.14?** Choose **What’s New in Python 3.14**, review the target, confirm it, and submit. The job shows synthetic evidence and a sample answer. It uses the same sample for all fixture questions. Refresh the tab to check that the job and evidence remain available while Termux runs.

The built-in choices use the canonical URLs below. A custom URL must match an approved path on one of the same hosts. For example, the bare `python.org` redirect is outside the reader’s host list. Use the `www.python.org` address shown here. [What's New in Python 3.14](https://docs.python.org/3/whatsnew/3.14.html) · [Python 3.14.0 release](https://www.python.org/downloads/release/python-3140/)

Each completed job appears in local history. The history controls let you export the saved records to a local JSON download or explicitly delete the saved history after active jobs end.

## Live access and probes

A confirmed live job sends your reviewed question and the selected page’s bounded public excerpt to NVIDIA. Choose public, non-sensitive questions. Provider access, quota, and charges depend on your NVIDIA account. A probe sends one small synthetic request for the model you choose.

Stop the fixture with **Ctrl+C**. In Bash in the `astra` directory, enter your NVIDIA key at the hidden prompt. Keeping the launch in a subshell clears the exported value when the subshell exits. The value stays out of the command you type.

```bash
(
  read -r -s -p 'NVIDIA API key: ' NVIDIA_API_KEY
  printf '\n'
  export NVIDIA_API_KEY
  bash scripts/run.sh --probe nvidia/nemotron-3-ultra-550b-a55b
  bash scripts/run.sh --probe z-ai/glm-5.3
  bash scripts/run.sh --live
  unset NVIDIA_API_KEY
)
```

Run either probe individually if you only want to test one model. For live mode, open its fresh access link. Select a model, enter the same sample question, and confirm both the official source and the disclosure. Once the job completes, verify the source URL, actual fetch status, captured excerpt, and citation. For a fair comparison, submit the same question and source again with the other model and record each outcome and provider latency.

NVIDIA documents both model IDs. Its catalog currently marks GLM 5.3’s free endpoint deprecated and lists a partner endpoint. The probe checks what your key can access. [Nemotron API reference](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/apireference) · [GLM 5.3 catalog](https://build.nvidia.com/z-ai/glm-5-3/build) · [GLM 5.3 API reference](https://docs.api.nvidia.com/nim/reference/z-ai-glm-5-3-infer)

## Input and read-aloud

Type directly or use your Android keyboard’s dictation button if available. The keyboard controls whether its dictation works offline. Always review the text before submitting. The web app offers read-aloud when the browser reports a local speech voice. Its offline status remains unverified until tested on the tablet. Use the visible stop control to interrupt speech.

For a dedicated on-device path, the optional [Android voice helper](android-voice/README.md) provides reviewed text transfer and local text-to-speech on supported Android devices. The tablet can run the core app using just Termux and the browser.

## Project and checks

- `assistant/` contains the API, worker, SQLite migrations, approved source reader, and NVIDIA adapter.
- `web/` contains the static tablet UI.
- `android-voice/` contains the optional native voice helper source.
- `scripts/` contains the setup, doctor, and launch entry points.
- `tests/` contains the standard-library test suite.

```bash
python -m unittest discover -s tests -v
```

See [Verification](VERIFICATION.md) for the checks run in the build workspace and [Tablet Smoke Test](TABLET_SMOKE_TEST.md) for the five-minute owner check. The next Phase 1 task is to run that checklist on the target ARM64 tablet with the owner’s key.
