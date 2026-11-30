# Five-minute tablet smoke test

Start once [setup](README.md#start-in-termux) is complete. Keep Termux running during each refresh check. Mark the result for each step.

| Step | Expected result | Status |
| --- | --- | --- |
| 1. Run `bash scripts/run.sh --fixture` and open the printed access link in Chrome on the same tablet. | The page opens on `127.0.0.1:8765` and shows Fixture mode · synthetic. | NOT RUN on tablet |
| 2. Type or dictate “What changed about free threading in Python 3.14?” and review the text. Choose and confirm the Python documentation source. | The question and approved URL are visible before submission. | NOT RUN on tablet |
| 3. Submit, then refresh. Open the job from history if needed. | The result returns with a synthetic excerpt and a citation. | NOT RUN on tablet |
| 4. Turn on airplane mode and confirm Wi-Fi and mobile data are off. Use a local fixture and tap read-aloud if a local browser voice is offered. If using the optional helper, test reviewed speech recognition and read-aloud there as well. | Recognition produces reviewable text and TTS plays audio with networking off. Record each voice component separately. Typed input works throughout. | NOT RUN on tablet |
| 5. Reconnect. Stop the fixture, enter the key locally, run the two probes and launch live mode as shown in the README. | Each selected model reports an outcome and latency. Provider access can vary. | NOT RUN with owner key |
| 6. Choose the Python 3.14 documentation, confirm the live disclosure, and run the example question. Refresh and review the result. If both models accepted the probe, repeat with the second model. | A successful job shows the actual HTTP status, exact source, captured excerpt, evidence citation and model timing. A blocked fetch or provider failure appears as a failure. | NOT RUN on tablet |

Record the tablet model, Android and Termux versions, speech input and output results, exact model IDs, provider outcomes, whether the citations matched the captures, and approximate model latency. Keep the key out of logs and screenshots.
