import { useEffect, useId, useState } from "react";
import { RotateCcw, Square, Volume2 } from "lucide-react";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import {
  getSpeechCapability,
  speakText,
  stopSpeaking,
  toSpeechLocale,
  type VoiceMatch,
} from "../../utils/speechSynthesis";

type SpeakButtonProps = {
  text: string;
  language?: Language;
  label?: string;
  compact?: boolean;
  showVoiceSelector?: boolean;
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
    voiceLabel: string;
    autoVoice: string;
    nonIndianFallback: (voiceName: string, matchedLang: string, requestedLocale: string) => string;
  }
> = {
  en: {
    listen: "Listen",
    stop: "Stop",
    replay: "Replay",
    unsupported: "Voice playback is not supported in this browser. Read the text shown on screen.",
    noVoice: "Your browser does not have an English (en-IN) or English voice installed. Read the text shown on screen.",
    failed: "Could not play audio. Try again or read the text shown on screen.",
    voiceLabel: "Voice",
    autoVoice: "Auto (prefer en-IN)",
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `Using browser voice "${voiceName}" (${matchedLang}); no ${requestedLocale} voice is installed on this device.`,
  },
  hi: {
    listen: "सुनें",
    stop: "रोकें",
    replay: "फिर से सुनें",
    unsupported: "इस ब्राउज़र में वॉइस प्लेबैक उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    noVoice: "आपके ब्राउज़र में हिंदी (hi-IN) आवाज़ उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    failed: "ऑडियो चलाया नहीं जा सका। कृपया फिर कोशिश करें या पाठ पढ़ें।",
    voiceLabel: "आवाज़",
    autoVoice: "स्वतः (hi-IN प्राथमिकता)",
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `ब्राउज़र आवाज़ "${voiceName}" (${matchedLang}) का उपयोग किया जा रहा है; इस डिवाइस पर ${requestedLocale} आवाज़ उपलब्ध नहीं है।`,
  },
  mr: {
    listen: "ऐका",
    stop: "थांबवा",
    replay: "पुन्हा ऐका",
    unsupported: "या ब्राउझरमध्ये आवाज प्लेबॅक उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.",
    noVoice: "तुमच्या ब्राउझरमध्ये मराठी (mr-IN) आवाज उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.",
    failed: "आवाज वाजवता आला नाही. कृपया पुन्हा प्रयत्न करा किंवा मजकूर वाचा.",
    voiceLabel: "आवाज",
    autoVoice: "आपोआप (mr-IN प्राधान्य)",
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `ब्राउझर आवाज "${voiceName}" (${matchedLang}) वापरला जात आहे; या डिव्हाइसवर ${requestedLocale} आवाज उपलब्ध नाही.`,
  },
};

export default function SpeakButton({
  text,
  language: overrideLanguage,
  label,
  compact = false,
  showVoiceSelector = false,
}: SpeakButtonProps) {
  const { language: ctxLanguage } = useLanguage();
  const lang = overrideLanguage ?? ctxLanguage;
  const copy = LABELS[lang];
  const selectId = useId();
  const [speaking, setSpeaking] = useState(false);
  const [hasPlayed, setHasPlayed] = useState(false);
  const [notice, setNotice] = useState("");
  const [selectedVoiceURI, setSelectedVoiceURI] = useState<string>("");
  const [capability, setCapability] = useState(() => getSpeechCapability(lang));

  useEffect(() => {
    const refresh = () => {
      setCapability(getSpeechCapability(lang, selectedVoiceURI || null));
    };
    refresh();
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      return;
    }
    const synth = window.speechSynthesis;
    synth.addEventListener?.("voiceschanged", refresh);
    return () => {
      synth.removeEventListener?.("voiceschanged", refresh);
      stopSpeaking();
    };
  }, [lang, selectedVoiceURI]);

  if (!text.trim()) return null;

  const requestedLocale = toSpeechLocale(lang);

  function handleToggle() {
    if (speaking) {
      stopSpeaking();
      setSpeaking(false);
      return;
    }

    setNotice("");
    const started = speakText(text, lang, {
      preferredVoiceURI: selectedVoiceURI || null,
      onStart: (match: VoiceMatch) => {
        setSpeaking(true);
        setHasPlayed(true);
        if (
          match.matchKind === "same_language_other_region" &&
          match.voice &&
          match.matchedLang
        ) {
          setNotice(
            copy.nonIndianFallback(match.voice.name, match.matchedLang, requestedLocale),
          );
        }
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
      <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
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
        {showVoiceSelector && capability.availableVoices.length > 0 && (
          <label
            htmlFor={selectId}
            style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: "0.76rem", color: "#334155" }}
          >
            <span>{copy.voiceLabel}:</span>
            <select
              id={selectId}
              className="citizen-page__select"
              style={{ width: "auto", padding: "3px 6px", fontSize: "0.76rem" }}
              value={selectedVoiceURI}
              onChange={(event) => setSelectedVoiceURI(event.target.value)}
            >
              <option value="">{copy.autoVoice}</option>
              {capability.availableVoices.map((voice) => (
                <option key={voice.voiceURI || voice.name} value={voice.voiceURI || voice.name}>
                  {voice.name} ({voice.lang})
                </option>
              ))}
            </select>
          </label>
        )}
      </span>
      {notice && (
        <small role="status" style={{ color: "#92400e", fontSize: "0.76rem", lineHeight: 1.35 }}>
          {notice}
        </small>
      )}
    </span>
  );
}
