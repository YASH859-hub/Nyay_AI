import { useEffect, useRef, useState } from "react";
import { Check, Mic, Square, Trash2 } from "lucide-react";
import { citizenApi } from "../../../api/citizen";
import { useLanguage } from "../../../i18n/LanguageContext";
import { VoiceRecorder } from "../../../utils/voiceRecorder";
import StateNotice from "../StateNotice";
import { MAX_VOICE_SECONDS } from "./submitTypes";

type VoiceInputPanelProps = {
  onAcceptTranscript: (text: string) => void;
};

export default function VoiceInputPanel({
  onAcceptTranscript,
}: VoiceInputPanelProps) {
  const { language, t } = useLanguage();
  const recorderRef = useRef<VoiceRecorder | null>(null);
  const [consent, setConsent] = useState(false);
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [draftTranscript, setDraftTranscript] = useState("");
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
        language,
        consent,
      );
      const data = response.data as {
        complaint_text?: string | null;
        fallback?: string | null;
        uncertainty?: string | null;
      };
      const text = data.complaint_text?.trim() || "";
      if (!text) {
        if (data.fallback === "text_or_retry" || data.uncertainty === "unavailable") {
          setError(
            "Speech transcription service is currently unavailable. Please type your complaint or retry shortly.",
          );
        } else {
          setError("No speech could be transcribed. Please try again or type your complaint.");
        }
        return;
      }
      setDraftTranscript(text);
      setShowPreview(true);
    } catch {
      setError("Speech transcription is currently unavailable. Please type your complaint.");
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
    onAcceptTranscript(clean);
    setDraftTranscript("");
    setShowPreview(false);
    setSeconds(0);
  }

  function handleDiscard() {
    setDraftTranscript("");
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

      {error && <StateNotice variant="error" message={error} />}

      {showPreview && (
        <div style={{ display: "grid", gap: 8 }}>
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
            onChange={(event) => setDraftTranscript(event.target.value)}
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
