# Astra Voice for Android

This optional foreground helper uses Android’s on-device speech recognizer and a local text-to-speech voice. It works with the Termux app through text you choose to copy and paste. The typed Astra web app runs independently.

## Build on a development computer

Use Android 12 or newer (API 31 or higher) for the device. Build with Android SDK Platform 35, SDK Build-Tools 35.0.0, JDK 17 and Gradle 8.9. Android Studio can open this directory as a Gradle project. The build uses the Android Gradle plugin and Android platform APIs.

```sh
cd astra/android-voice
gradle --no-daemon :app:assembleDebug
```

The optional debug APK is written to `app/build/outputs/apk/debug/app-debug.apk`.

## Verify both routes in airplane mode

1. In Android settings, install the device’s offline recognition model and local text-to-speech voice for your language. Menu names and available languages depend on the installed speech services. Open Astra in fixture mode and confirm you can submit a typed question first.
2. Turn on airplane mode and turn off Wi-Fi if Android restores it. Keep Termux running. Open **Astra Voice**, set the speech language tag if needed, and tap **Listen**. Grant the microphone permission, then tap **Listen** again. Say “What changed about free threading in Python 3.14?” and tap **Stop listening** if the recognizer is still listening.
3. Confirm that **Transcript ready** appears. Review and edit the text, tap **Copy reviewed transcript**, and paste it into Astra in the browser. Choose and confirm the Python 3.14 source. Submit and wait for the synthetic fixture answer. Refresh and confirm you can reopen the result.
4. Copy the answer text, return to Astra Voice, tap **Paste answer**, and then tap **Read aloud**. Confirm you hear the answer while still offline and can stop playback.
5. Test microphone denial by revoking permission in the app’s Android settings. Confirm the helper shows the denial and you can still enter text in Astra. Also switch away during a fresh capture and verify that Android’s microphone indicator turns off.

Record the device, Android version, language tag, and results for recognition and playback separately. Android 13 and later must report an installed language model to start recognition. Android 12 and 12L use the on-device service’s response for the chosen language. The helper accepts voices whose Android engine reports local synthesis and does not report a missing download. Airplane-mode playback on your device verifies the route.

The manifest requests only microphone access. Capture and playback stop when the helper leaves the foreground. The app keeps the editable fields in memory. Copied text goes to the Android clipboard, where the system may keep it temporarily. The helper marks copied transcripts as sensitive to suppress Android clipboard previews where supported.

[Android SpeechRecognizer](https://developer.android.com/reference/android/speech/SpeechRecognizer) · [Android RecognitionSupport](https://developer.android.com/reference/android/speech/RecognitionSupport) · [Android TTS Voice](https://developer.android.com/reference/android/speech/tts/Voice)
