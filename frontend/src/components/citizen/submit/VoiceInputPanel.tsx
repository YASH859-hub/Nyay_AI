import { useEffect, useRef, useState } from "react";
import { Check, Mic, RotateCcw, Square, Trash2 } from "lucide-react";
import { citizenApi } from "../../../api/citizen";
import { useLanguage } from "../../../i18n/LanguageContext";
import type { Language } from "../../../i18n/translations";
import { deriveTitleFromTranscript } from "../../../utils/voiceTitle";
import { VoiceRecorder } from "../../../utils/voiceRecorder";
import SpeakButton from "../SpeakButton";
import StateNotice from "../StateNotice";
import { MAX_VOICE_SECONDS, TITLE_MAX_LENGTH } from "./submitTypes";

export type VoiceTranscriptMeta = {
  detectedLanguage?: Language;
  suggestedTitle?: string;
  languageDetectionMethod?: string;
  languageFallbackUsed?: boolean;
};

type VoiceInputPanelProps = {
  onAcceptTranscript: (text: string, meta?: VoiceTranscriptMeta) => void;
};

type CaptureLocaleMode = "auto" | Language;

function toLanguageCode(code: string | null | undefined): Language | undefined {
  if (!code) return undefined;
  const lower = code.toLowerCase();
  if (lower.startsWith("mr")) return "mr";
  if (lower.startsWith("hi")) return "hi";
  if (lower.startsWith("en")) return "en";
  return undefined;
}

function formatLanguageLabel(code: string | null | undefined): string {
  const lang = toLanguageCode(code);
  if (lang === "mr") return "Marathi (mr-IN)";
  if (lang === "hi") return "Hindi (hi-IN)";
  if (lang === "en") return "English (en-IN)";
  return "Unknown";
}

export default function VoiceInputPanel({
  onAcceptTranscript,
}: VoiceInputPanelProps) {
  const { language, t } = useLanguage();
  const recorderRef = useRef<VoiceRecorder | null>(null);
  const [consent, setConsent] = useState(false);
  const [localeMode, setLocaleMode] = useState<CaptureLocaleMode>("auto");
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [draftTranscript, setDraftTranscript] = useState("");
  const [draftTitle, setDraftTitle] = useState("");
  const [detectedLanguage, setDetectedLanguage] = useState<string | null>(null);
  const [languageProbability, setLanguageProbability] = useState<number | null>(null);
  const [detectionMethod, setDetectionMethod] = useState<string>("explicit");
  const [fallbackUsed, setFallbackUsed] = useState(false);
  const [showPreview, setShowPreview] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    return () => {
      recorderRef.current?.cancel();
    };
  }, []);

  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => {
      setSeconds((prev) => Math.min(prev + 1, MAX_VOICE_SECONDS));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [recording]);

  async function transcribeBlob(wavBlob: Blob) {
    setTranscribing(true);
    setError("");
    try {
      const formData = new FormData();
      formData.append("file", wavBlob, "complaint.wav");
      const response = await citizenApi.transcribeSpeech(
        formData,
        localeMode,
        consent,
      );
      const data = response.data as {
        complaint_text?: string | null;
        suggested_title?: string | null;
        language?: string | null;
        language_probability?: number | null;
        language_detection_method?: string;
        language_fallback_used?: boolean;
        fallback?: string | null;
        uncertainty?: string | null;
      };
      const text = data.complaint_text?.trim() || "";
      if (!text) {
        if (data.fallback === "text_or_retry" || data.uncertainty === "unavailable") {
          setError(
            "Speech transcription service is currently unavailable. Please retry or type your complaint.",
          );
        } else {
          setError("No speech could be transcribed (silence or unclear audio). Please try again or type your complaint.");
        }
        return;
      }
      setDraftTranscript(text);
      setDraftTitle(
        (data.suggested_title?.trim() || deriveTitleFromTranscript(text, TITLE_MAX_LENGTH)).slice(
          0,
          TITLE_MAX_LENGTH,
        ),
      );
      setDetectedLanguage(data.language ?? null);
      setLanguageProbability(
        typeof data.language_probability === "number" ? data.language_probability : null,
      );
      setDetectionMethod(data.language_detection_method ?? (localeMode === "auto" ? "automatic" : "explicit"));
      setFallbackUsed(Boolean(data.language_fallback_used));
      setShowPreview(true);
    } catch {
      setError("Speech transcription failed due to a network or provider error. Please retry or type your complaint.");
    } finally {
      setTranscribing(false);
    }
  }

  async function handleStart() {
    if (!consent || recording || transcribing) return;
    setError("");
    setSeconds(0);
    setDraftTranscript("");
    setShowPreview(false);

    const recorder = new VoiceRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start(() => {
        setRecording(false);
        void recorder
          .stopAndConvert()
          .then((wav) => transcribeBlob(wav))
          .catch(() => {
            setError("Could not process recorded audio. Please try again.");
          });
      });
      setRecording(true);
    } catch (err) {
      const code = err instanceof Error ? err.message : "";
      if (code === "MICROPHONE_PERMISSION_DENIED") {
        setError("Microphone permission was denied. Allow access in browser settings to record.");
      } else if (code === "MICROPHONE_NOT_FOUND") {
        setError("No microphone was detected on this device.");
      } else if (code === "VOICE_RECORDING_UNSUPPORTED") {
        setError("Voice recording is not supported in this browser.");
      } else {
        setError("Could not start microphone recording. Please try again.");
      }
    }
  }

  async function handleStop() {
    const recorder = recorderRef.current;
    if (!recorder) return;
    setRecording(false);
    setError("");
    try {
      const wavBlob = await recorder.stopAndConvert();
      await transcribeBlob(wavBlob);
    } catch (err) {
      const code = err instanceof Error ? err.message : "";
      if (code === "VOICE_AUDIO_TOO_LONG") {
        setError("Recording exceeded 30 seconds. Please record a shorter clip.");
      } else if (code === "VOICE_AUDIO_TOO_LARGE") {
        setError("Recording exceeded 2 MiB. Please record a shorter clip.");
      } else {
        setError("Could not process recorded audio. Please try again.");
      }
    } finally {
      recorderRef.current = null;
    }
  }

  function handleAccept() {
    const clean = draftTranscript.trim();
    if (!clean) return;
    const finalTitle = draftTitle.trim() || deriveTitleFromTranscript(clean, TITLE_MAX_LENGTH);
    onAcceptTranscript(clean, {
      detectedLanguage: toLanguageCode(detectedLanguage),
      suggestedTitle: finalTitle || undefined,
      languageDetectionMethod: detectionMethod,
      languageFallbackUsed: fallbackUsed,
    });
    setDraftTranscript("");
    setDraftTitle("");
    setDetectedLanguage(null);
    setLanguageProbability(null);
    setFallbackUsed(false);
    setShowPreview(false);
    setSeconds(0);
  }

  function handleDiscard() {
    setDraftTranscript("");
    setDraftTitle("");
    setDetectedLanguage(null);
    setLanguageProbability(null);
    setFallbackUsed(false);
    setShowPreview(false);
    setSeconds(0);
    setError("");
  }

  const formattedTime = `00:${String(seconds).padStart(2, "0")} / 00:${MAX_VOICE_SECONDS}`;

  return (
    <div className="submit-voice-panel">
      <div>
        <strong style={{ color: "#0f2547", fontSize: 14 }}>
          {t("submitVoiceTitle")}
        </strong>
        <p className="submit-section__subtitle">{t("submitVoiceHint")}</p>
      </div>

      <label className="submit-voice-consent" htmlFor="voice-consent">
        <input
          id="voice-consent"
          type="checkbox"
          checked={consent}
          onChange={(event) => setConsent(event.target.checked)}
        />
        <span>{t("submitVoiceConsent")}</span>
      </label>

      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <label htmlFor="voice-locale-mode" style={{ fontSize: 12, fontWeight: 700, color: "#0f2547" }}>
          Language:
        </label>
        <select
          id="voice-locale-mode"
          className="citizen-page__select"
          style={{ width: "auto", minWidth: 180, padding: "4px 8px", fontSize: 13 }}
          value={localeMode}
          disabled={recording || transcribing}
          onChange={(event) => setLocaleMode(event.target.value as CaptureLocaleMode)}
        >
          <option value="auto">Auto-detect (Marathi / Hindi / English)</option>
          <option value="mr">Marathi (mr-IN)</option>
          <option value="hi">Hindi (hi-IN)</option>
          <option value="en">English (en-IN)</option>
        </select>
        <SpeakButton
          compact
          language={language}
          speechSource={{
            kind: "ui_message",
            messageKey: "voice_intake_hint",
            language,
          }}
          text={t("submitVoiceHint")}
        />
      </div>

      <div className="submit-voice-controls">
        {!recording ? (
          <button
            type="button"
            className="citizen-page__button"
            disabled={!consent || transcribing}
            onClick={() => void handleStart()}
          >
            <Mic size={16} aria-hidden="true" />
            {transcribing ? t("pleaseWait") : t("submitVoiceStart")}
          </button>
        ) : (
          <button
            type="button"
            className="citizen-page__button secondary"
            onClick={() => void handleStop()}
          >
            <Square size={15} aria-hidden="true" />
            {t("submitVoiceStop")}
          </button>
        )}

        {recording && (
          <span className="citizen-meta-row" role="status" aria-live="polite">
            <span className="submit-recording-dot" aria-hidden="true" />
            <strong style={{ fontSize: 13, color: "#991b1b" }}>
              {t("submitVoiceRecording")}
            </strong>
          </span>
        )}

        <span className="submit-voice-timer">{formattedTime}</span>
      </div>

      {error && (
        <div style={{ display: "grid", gap: 6 }}>
          <StateNotice variant="error" message={error} />
          {consent && !recording && !transcribing && (
            <div>
              <button
                type="button"
                className="citizen-page__button secondary"
                style={{ minHeight: 34, padding: "4px 12px", fontSize: 12 }}
                onClick={() => void handleStart()}
              >
                <RotateCcw size={13} aria-hidden="true" />
                Retry recording
              </button>
            </div>
          )}
        </div>
      )}

      {showPreview && (
        <div style={{ display: "grid", gap: 8 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
            <span
              style={{
                padding: "2px 8px",
                borderRadius: 999,
                background: fallbackUsed ? "#fef3c7" : "#dbeafe",
                color: fallbackUsed ? "#92400e" : "#1e40af",
                fontWeight: 700,
              }}
            >
              {detectionMethod === "automatic" ? "Detected" : "Selected"}: {formatLanguageLabel(detectedLanguage)}
              {languageProbability != null ? ` (${Math.round(languageProbability * 100)}%)` : ""}
            </span>
            <SpeakButton
              compact
              showVoiceSelector
              preferredLanguage={toLanguageCode(detectedLanguage) ?? language}
              text={draftTranscript}
            />
          </div>
          {fallbackUsed && (
            <small role="status" style={{ color: "#92400e", fontSize: 12 }}>
              Automatic language detection was uncertain. Please confirm or select Marathi, Hindi, or English above.
            </small>
          )}
          <label
            htmlFor="voice-suggested-title"
            style={{ fontSize: 12, fontWeight: 700, color: "#0f2547" }}
          >
            Generated title (editable)
          </label>
          <input
            id="voice-suggested-title"
            className="citizen-page__input"
            type="text"
            maxLength={TITLE_MAX_LENGTH}
            value={draftTitle}
            onChange={(event) => setDraftTitle(event.target.value)}
          />
          <label
            htmlFor="voice-transcript-preview"
            style={{ fontSize: 12, fontWeight: 700, color: "#0f2547" }}
          >
            {t("submitVoicePreviewLabel")}
          </label>
          <textarea
            id="voice-transcript-preview"
            className="citizen-page__textarea"
            value={draftTranscript}
            onChange={(event) => {
              const nextText = event.target.value;
              setDraftTranscript(nextText);
              if (!draftTitle.trim()) {
                setDraftTitle(deriveTitleFromTranscript(nextText, TITLE_MAX_LENGTH));
              }
            }}
          />
          <div className="citizen-page__actions" style={{ justifyContent: "flex-start" }}>
            <button
              type="button"
              className="citizen-page__button"
              disabled={!draftTranscript.trim()}
              onClick={handleAccept}
            >
              <Check size={15} aria-hidden="true" />
              {t("submitVoiceUseTranscript")}
            </button>
            <button
              type="button"
              className="citizen-page__button secondary"
              onClick={handleDiscard}
            >
              <Trash2 size={15} aria-hidden="true" />
              {t("submitVoiceDiscard")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
