package local.astra.voice;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioAttributes;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PersistableBundle;
import android.speech.RecognitionListener;
import android.speech.RecognitionSupport;
import android.speech.RecognitionSupportCallback;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;
import android.text.InputFilter;
import android.text.InputType;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.IllformedLocaleException;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;

/** A foreground-only voice input and output companion. */
public final class VoiceActivity extends Activity {
    private static final int MICROPHONE_REQUEST = 1;
    private static final int QUESTION_LIMIT = 1200;
    private static final String SENSITIVE_CLIP = "android.content.extra.IS_SENSITIVE";

    private final Handler handler = new Handler(Looper.getMainLooper());
    private EditText language;
    private EditText transcript;
    private EditText answer;
    private TextView inputStatus;
    private TextView outputStatus;
    private Button listen;
    private Button stopListening;
    private Button speak;
    private Button stopSpeaking;
    private SpeechRecognizer recognizer;
    private boolean capturing;
    private boolean destroyed;
    private TextToSpeech tts;
    private boolean ttsReady;
    private String utterance;
    private final Runnable recognitionDeadline = () -> finishRecognition(
            "Interrupted. Recognition took too long.");

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(createContent());
        if (SpeechRecognizer.isOnDeviceRecognitionAvailable(this)) {
            inputStatus.setText("Ready. Tap Listen to start.");
        } else {
            inputStatus.setText("On-device recognition is unavailable on this device.");
            listen.setEnabled(false);
        }
        tts = new TextToSpeech(this, status -> handler.post(() -> initializeTts(status)));
    }

    private View createContent() {
        ScrollView page = new ScrollView(this);
        page.setFillViewport(true);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        int padding = dp(20);
        content.setPadding(padding, padding, padding, padding);
        content.setFocusableInTouchMode(true);
        page.addView(content);

        TextView title = label(content, "Astra Voice", 28);
        title.setAccessibilityHeading(true);
        label(content, "Review the transcript here, then paste it into your Astra question. "
                + "To hear a reply, copy it in Astra and paste it below.", 16);

        language = editor(content, "Speech language tag", 1, 40);
        language.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        language.setSingleLine(true);
        language.setText(Locale.getDefault().toLanguageTag());

        TextView inputHeading = label(content, "Voice input", 21);
        inputHeading.setAccessibilityHeading(true);
        inputStatus = status(content);
        LinearLayout capture = row(content);
        listen = button(capture, "Listen", this::requestRecognition);
        stopListening = button(capture, "Stop listening", this::stopRecognition);
        stopListening.setEnabled(false);
        transcript = editor(content, "Review transcript", 3, QUESTION_LIMIT);
        button(content, "Copy reviewed transcript", this::copyTranscript);

        TextView outputHeading = label(content, "Read aloud", 21);
        outputHeading.setAccessibilityHeading(true);
        outputStatus = status(content);
        outputStatus.setText("Checking the speech engine for local voices.");
        answer = editor(content, "Answer to read aloud", 4, TextToSpeech.getMaxSpeechInputLength());
        button(content, "Paste answer", this::pasteAnswer);
        LinearLayout playback = row(content);
        speak = button(playback, "Read aloud", this::speakAnswer);
        stopSpeaking = button(playback, "Stop speaking", () -> stopVoice("Interrupted."));
        speak.setEnabled(false);
        stopSpeaking.setEnabled(false);
        content.requestFocus();
        return page;
    }

    private void requestRecognition() {
        Locale locale = speechLocale(inputStatus);
        if (locale == null) {
            return;
        }
        if (!SpeechRecognizer.isOnDeviceRecognitionAvailable(this)) {
            inputStatus.setText("On-device recognition is unavailable on this device.");
            return;
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] { Manifest.permission.RECORD_AUDIO }, MICROPHONE_REQUEST);
            return;
        }

        stopVoice("Interrupted.");
        listen.setEnabled(false);
        stopListening.setEnabled(true);
        inputStatus.setText("Checking on-device recognition.");
        Intent request = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, locale.toLanguageTag())
                .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
                .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false);
        try {
            recognizer = SpeechRecognizer.createOnDeviceSpeechRecognizer(this);
            SpeechRecognizer active = recognizer;
            active.setRecognitionListener(new CaptureListener(active));
            handler.postDelayed(recognitionDeadline, 45_000);
            if (Build.VERSION.SDK_INT >= 33) {
                checkInstalledLanguage(active, request, locale);
            } else {
                beginListening(active, request);
            }
        } catch (RuntimeException error) {
            finishRecognition("Could not start on-device recognition.");
        }
    }

    @android.annotation.TargetApi(33)
    private void checkInstalledLanguage(SpeechRecognizer active, Intent request, Locale locale) {
        active.checkRecognitionSupport(request, getMainExecutor(), new RecognitionSupportCallback() {
            @Override
            public void onSupportResult(RecognitionSupport support) {
                if (recognizer != active) {
                    return;
                }
                boolean installed = support.getInstalledOnDeviceLanguages().stream().anyMatch(
                        tag -> matchesLocale(locale, Locale.forLanguageTag(tag.replace('_', '-'))));
                if (installed) {
                    beginListening(active, request);
                } else {
                    finishRecognition("This language is unavailable in the installed on-device "
                            + "speech models. Check Android speech settings or use typed input.");
                }
            }

            @Override
            public void onError(int error) {
                if (recognizer == active) {
                    finishRecognition("Android could not verify the installed recognition language. "
                            + "Check Android speech settings or use typed input.");
                }
            }
        });
    }

    private void beginListening(SpeechRecognizer active, Intent request) {
        try {
            active.startListening(request);
            capturing = true;
            inputStatus.setText("Listening on-device.");
        } catch (RuntimeException error) {
            finishRecognition("Could not start on-device recognition.");
        }
    }

    private void stopRecognition() {
        if (recognizer == null) {
            return;
        }
        if (!capturing) {
            finishRecognition("Interrupted.");
            return;
        }
        try {
            capturing = false;
            stopListening.setEnabled(false);
            inputStatus.setText("Preparing transcript.");
            recognizer.stopListening();
        } catch (RuntimeException error) {
            finishRecognition("Interrupted.");
        }
    }

    private void finishRecognition(String message) {
        handler.removeCallbacks(recognitionDeadline);
        SpeechRecognizer active = recognizer;
        recognizer = null;
        capturing = false;
        if (active != null) {
            active.destroy();
        }
        listen.setEnabled(SpeechRecognizer.isOnDeviceRecognitionAvailable(this));
        stopListening.setEnabled(false);
        inputStatus.setText(message);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == MICROPHONE_REQUEST) {
            boolean granted = results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED;
            inputStatus.setText(granted ? "Ready. Tap Listen to start."
                    : "Microphone permission denied. You can allow it in Android app settings.");
        }
    }

    private final class CaptureListener implements RecognitionListener {
        private final SpeechRecognizer active;

        private CaptureListener(SpeechRecognizer active) {
            this.active = active;
        }

        @Override public void onReadyForSpeech(Bundle parameters) {}
        @Override public void onBeginningOfSpeech() {}
        @Override public void onRmsChanged(float rms) {}
        @Override public void onBufferReceived(byte[] buffer) {}
        @Override public void onPartialResults(Bundle results) {}
        @Override public void onEvent(int type, Bundle parameters) {}

        @Override
        public void onEndOfSpeech() {
            if (recognizer == active) {
                capturing = false;
                inputStatus.setText("Preparing transcript.");
            }
        }

        @Override
        public void onError(int error) {
            if (recognizer != active) {
                return;
            }
            String message = switch (error) {
                case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Microphone permission denied.";
                case SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED,
                        SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE ->
                        "This language is unavailable for on-device recognition.";
                case SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT ->
                        "No speech was recognized. Tap Listen to try again.";
                default -> "On-device recognition stopped. Tap Listen to try again.";
            };
            finishRecognition(message);
        }

        @Override
        public void onResults(Bundle results) {
            if (recognizer != active) {
                return;
            }
            ArrayList<String> options = results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
            if (options == null || options.isEmpty() || options.get(0) == null
                    || options.get(0).trim().isEmpty()) {
                finishRecognition("No speech was recognized. Tap Listen to try again.");
                return;
            }
            transcript.setText(options.get(0).trim());
            finishRecognition("Transcript ready. Review or edit it before copying.");
        }
    }

    private void initializeTts(int status) {
        if (destroyed) {
            return;
        }
        ttsReady = status == TextToSpeech.SUCCESS;
        if (!ttsReady) {
            outputStatus.setText("Speech output unavailable.");
            return;
        }
        tts.setAudioAttributes(new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANCE_ACCESSIBILITY)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build());
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) { reportVoice(id, "Speaking.", false); }
            @Override public void onDone(String id) { reportVoice(id, "Ready.", true); }
            @SuppressWarnings("deprecation")
            @Override public void onError(String id) { reportVoice(id, "Speech output failed.", true); }
            @Override public void onStop(String id, boolean interrupted) {
                reportVoice(id, "Interrupted.", true);
            }
        });
        speak.setEnabled(true);
        outputStatus.setText("Ready to check for an installed local voice for the selected language.");
    }

    private void speakAnswer() {
        String text = answer.getText().toString().trim();
        if (text.isEmpty()) {
            outputStatus.setText("Paste or enter the answer first.");
            return;
        }
        Locale locale = speechLocale(outputStatus);
        if (locale == null || !ttsReady) {
            return;
        }
        if (recognizer != null) {
            finishRecognition("Interrupted.");
        }
        Set<Voice> voices = tts.getVoices();
        Voice localVoice = voices == null ? null : voices.stream()
                .filter(VoiceActivity::isInstalledLocalVoice)
                .filter(voice -> matchesLocale(locale, voice.getLocale()))
                .sorted(Comparator.comparing((Voice voice) -> !locale.equals(voice.getLocale()))
                        .thenComparing(Voice::getName))
                .findFirst().orElse(null);
        if (localVoice == null || tts.setVoice(localVoice) != TextToSpeech.SUCCESS
                || !localVoice.equals(tts.getVoice())) {
            outputStatus.setText("No installed local voice found for " + locale.toLanguageTag()
                    + ". Check Android text-to-speech settings.");
            return;
        }
        utterance = UUID.randomUUID().toString();
        outputStatus.setText("Preparing local speech.");
        speak.setEnabled(false);
        stopSpeaking.setEnabled(true);
        if (tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, utterance) == TextToSpeech.ERROR) {
            stopVoice("Speech output failed.");
        }
    }

    private static boolean isInstalledLocalVoice(Voice voice) {
        Set<String> features = voice.getFeatures();
        return !voice.isNetworkConnectionRequired() && (features == null
                || !features.contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED));
    }

    private void reportVoice(String id, String message, boolean terminal) {
        handler.post(() -> {
            if (destroyed || utterance == null || !utterance.equals(id)) {
                return;
            }
            outputStatus.setText(message);
            if (terminal) {
                utterance = null;
                speak.setEnabled(true);
                stopSpeaking.setEnabled(false);
            }
        });
    }

    private void stopVoice(String message) {
        if (utterance == null) {
            return;
        }
        utterance = null;
        tts.stop();
        speak.setEnabled(ttsReady);
        stopSpeaking.setEnabled(false);
        outputStatus.setText(message);
    }

    private Locale speechLocale(TextView status) {
        try {
            Locale locale = new Locale.Builder()
                    .setLanguageTag(language.getText().toString().trim()).build();
            if (!locale.getLanguage().isEmpty()) {
                return locale;
            }
        } catch (IllformedLocaleException invalid) {
            // The field stays editable for correction.
        }
        status.setText("Enter a speech language tag such as en-US.");
        return null;
    }

    private static boolean matchesLocale(Locale requested, Locale installed) {
        return requested.getLanguage().equals(installed.getLanguage())
                && (requested.getScript().isEmpty() || installed.getScript().isEmpty()
                        || requested.getScript().equals(installed.getScript()))
                && (requested.getCountry().isEmpty() || installed.getCountry().isEmpty()
                        || requested.getCountry().equals(installed.getCountry()));
    }

    private void copyTranscript() {
        String text = transcript.getText().toString().trim();
        if (text.isEmpty()) {
            inputStatus.setText("Enter or record a transcript first.");
            return;
        }
        ClipData clip = ClipData.newPlainText("Reviewed Astra transcript", text);
        PersistableBundle extras = new PersistableBundle();
        extras.putBoolean(SENSITIVE_CLIP, true);
        clip.getDescription().setExtras(extras);
        getSystemService(ClipboardManager.class).setPrimaryClip(clip);
        inputStatus.setText("Transcript copied. Paste it into Astra to review and submit.");
    }

    private void pasteAnswer() {
        ClipData clip = getSystemService(ClipboardManager.class).getPrimaryClip();
        CharSequence text = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
        if (text == null || text.length() == 0) {
            outputStatus.setText("No plain-text answer found in the clipboard.");
            return;
        }
        if (text.length() > TextToSpeech.getMaxSpeechInputLength()) {
            outputStatus.setText("This answer exceeds the speech engine limit. Paste a shorter excerpt.");
            return;
        }
        answer.setText(text.toString());
        outputStatus.setText("Answer ready. Tap Read aloud to hear it.");
    }

    private TextView label(LinearLayout parent, String text, int size) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(size);
        view.setPadding(0, dp(8), 0, dp(4));
        parent.addView(view);
        return view;
    }

    private TextView status(LinearLayout parent) {
        TextView view = label(parent, "", 16);
        view.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        return view;
    }

    private EditText editor(LinearLayout parent, String name, int lines, int maximum) {
        EditText editor = new EditText(this);
        editor.setId(View.generateViewId());
        label(parent, name, 16).setLabelFor(editor.getId());
        editor.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        editor.setImeOptions(EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        editor.setMinLines(lines);
        editor.setFilters(new InputFilter[] { new InputFilter.LengthFilter(maximum) });
        editor.setSaveEnabled(false);
        editor.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        parent.addView(editor, new LinearLayout.LayoutParams(-1, -2));
        return editor;
    }

    private LinearLayout row(LinearLayout parent) {
        LinearLayout row = new LinearLayout(this);
        parent.addView(row);
        return row;
    }

    private Button button(LinearLayout parent, String text, Runnable action) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText(text);
        button.setMinHeight(dp(48));
        button.setOnClickListener(view -> action.run());
        parent.addView(button, new LinearLayout.LayoutParams(-1, -2));
        if (parent.getOrientation() == LinearLayout.HORIZONTAL) {
            button.setLayoutParams(new LinearLayout.LayoutParams(0, -2, 1f));
        }
        return button;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onPause() {
        if (recognizer != null) {
            finishRecognition("Interrupted when Astra Voice left the foreground.");
        }
        stopVoice("Interrupted when Astra Voice left the foreground.");
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        handler.removeCallbacksAndMessages(null);
        if (recognizer != null) {
            recognizer.destroy();
            recognizer = null;
        }
        if (tts != null) {
            tts.shutdown();
            tts = null;
        }
        super.onDestroy();
    }
}
