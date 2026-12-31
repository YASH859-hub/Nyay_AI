import { useEffect, useState } from "react";
import { RotateCcw, Square, Volume2 } from "lucide-react";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import { speakText, stopSpeaking } from "../../utils/speechSynthesis";

type SpeakButtonProps = {
  text: string;
  language?: Language;
  label?: string;
  compact?: boolean;
};

const LABELS: Record<
  Language,
  {
    listen: string;
    stop: string;
    replay: string;
    unsupported: string;
    noVoice: string;
    failed: string;
  }
> = {
  en: {
    listen: "Listen",
    stop: "Stop",
    replay: "Replay",
    unsupported: "Voice playback is not supported in this browser. Read the text shown on screen.",
    noVoice: "Your browser does not have an English (en-IN) voice installed. Read the text shown on screen.",
    failed: "Could not play audio. Try again or read the text shown on screen.",
  },
  hi: {
    listen: "सुनें",
    stop: "रोकें",
    replay: "फिर से सुनें",
    unsupported: "इस ब्राउज़र में वॉइस प्लेबैक उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    noVoice: "आपके ब्राउज़र में हिंदी (hi-IN) आवाज़ उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    failed: "ऑडियो चलाया नहीं जा सका। कृपया फिर कोशिश करें या पाठ पढ़ें।",
  },
  mr: {
    listen: "ऐका",
    stop: "थांबवा",
    replay: "पुन्हा ऐका",
    unsupported: "या ब्राउझरमध्ये आवाज प्लेबॅक उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.",
    noVoice: "तुमच्या ब्राउझरमध्ये मराठी (mr-IN) आवाज उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.",
    failed: "आवाज वाजवता आला नाही. कृपया पुन्हा प्रयत्न करा किंवा मजकूर वाचा.",
  },
};

export default function SpeakButton({
  text,
  language: overrideLanguage,
  label,
  compact = false,
}: SpeakButtonProps) {
  const { language: ctxLanguage } = useLanguage();
  const lang = overrideLanguage ?? ctxLanguage;
  const copy = LABELS[lang];
  const [speaking, setSpeaking] = useState(false);
  const [hasPlayed, setHasPlayed] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    return () => {
      stopSpeaking();
    };
  }, []);

  if (!text.trim()) return null;

  function handleToggle() {
    if (speaking) {
      stopSpeaking();
      setSpeaking(false);
      return;
    }

    setNotice("");
    const started = speakText(text, lang, {
      onStart: () => {
        setSpeaking(true);
        setHasPlayed(true);
      },
      onEnd: () => {
        setSpeaking(false);
      },
      onError: (reason) => {
        setSpeaking(false);
        if (reason === "browser_unsupported") {
          setNotice(copy.unsupported);
        } else if (reason === "voice_unavailable_for_language") {
          setNotice(copy.noVoice);
        } else {
          setNotice(copy.failed);
        }
      },
    });
    if (!started) {
      setSpeaking(false);
    }
  }

  const buttonText = speaking
    ? copy.stop
    : hasPlayed
      ? copy.replay
      : label ?? copy.listen;

  return (
    <span
      style={{
        display: "inline-flex",
        flexDirection: "column",
        alignItems: "flex-start",
        gap: 4,
      }}
    >
      <button
        type="button"
        onClick={handleToggle}
        aria-label={buttonText}
        aria-pressed={speaking}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 5,
          padding: compact ? "3px 8px" : "5px 10px",
          borderRadius: 8,
          border: "1px solid #bfdbfe",
          background: speaking ? "#dbeafe" : "#fff",
          color: "#1e40af",
          cursor: "pointer",
          fontSize: compact ? "0.74rem" : "0.82rem",
          fontWeight: 600,
        }}
      >
        {speaking ? (
          <Square size={compact ? 11 : 13} aria-hidden="true" />
        ) : hasPlayed ? (
          <RotateCcw size={compact ? 11 : 13} aria-hidden="true" />
        ) : (
          <Volume2 size={compact ? 12 : 14} aria-hidden="true" />
        )}
        <span>{buttonText}</span>
      </button>
      {notice && (
        <small role="status" style={{ color: "#92400e", fontSize: "0.76rem", lineHeight: 1.35 }}>
          {notice}
        </small>
      )}
    </span>
  );
}
