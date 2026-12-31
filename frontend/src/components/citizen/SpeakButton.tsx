import { useEffect, useId, useState } from "react";
import { RotateCcw, Square, Volume2 } from "lucide-react";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import {
  getSpeechCapability,
  resolveTextSpeechLanguage,
  speakText,
  stopSpeaking,
  toSpeechLocale,
  type VoiceMatch,
} from "../../utils/speechSynthesis";

type SpeakButtonProps = {
  text: string;
  /** Language of the text itself if already known (overrides automatic script detection). */
  language?: Language;
  /** Preferred language of the citizen or grievance (e.g. `detail.original_language` or detected STT language). */
  preferredLanguage?: Language;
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
    noVoice: (locale: string) => string;
    exactUnavailable: (locale: string) => string;
    failed: string;
    voiceLabel: string;
    autoVoice: (locale: string) => string;
    nonIndianFallback: (voiceName: string, matchedLang: string, requestedLocale: string) => string;
    translationMissing: (preferredLabel: string) => string;
  }
> = {
  en: {
    listen: "Listen",
    stop: "Stop",
    replay: "Replay",
    unsupported: "Voice playback is not supported in this browser. Read the text shown on screen.",
    noVoice: (locale) =>
      `No ${locale} voice is installed in this browser. Read the text shown on screen.`,
    exactUnavailable: (locale) =>
      `Exact Indian voice (${locale}) is not installed on this device. No other accent was substituted automatically. Read the text on screen or pick an installed voice manually.`,
    failed: "Could not play audio. Try again or read the text shown on screen.",
    voiceLabel: "Voice",
    autoVoice: (locale) => `Auto (exact ${locale} only)`,
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `Using selected browser voice "${voiceName}" (${matchedLang}); not an Indian (${requestedLocale}) voice.`,
    translationMissing: (preferredLabel) =>
      `No ${preferredLabel} translation is available for this text. Original English text is kept on screen and spoken in en-IN only if installed.`,
  },
  hi: {
    listen: "सुनें",
    stop: "रोकें",
    replay: "फिर से सुनें",
    unsupported: "इस ब्राउज़र में वॉइस प्लेबैक उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    noVoice: (locale) =>
      `आपके ब्राउज़र में ${locale} आवाज़ उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।`,
    exactUnavailable: (locale) =>
      `इस डिवाइस पर सटीक भारतीय आवाज़ (${locale}) उपलब्ध नहीं है। कोई अन्य उच्चारण स्वतः उपयोग नहीं किया गया। कृपया स्क्रीन पर लिखा पाठ पढ़ें या उपलब्ध आवाज़ चुनें।`,
    failed: "ऑडियो चलाया नहीं जा सका। कृपया फिर कोशिश करें या पाठ पढ़ें।",
    voiceLabel: "आवाज़",
    autoVoice: (locale) => `स्वतः (केवल सटीक ${locale})`,
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `चयनित ब्राउज़र आवाज़ "${voiceName}" (${matchedLang}) का उपयोग किया जा रहा है; यह भारतीय (${requestedLocale}) आवाज़ नहीं है।`,
    translationMissing: (preferredLabel) =>
      `इस पाठ का ${preferredLabel} अनुवाद उपलब्ध नहीं है। मूल अंग्रेज़ी पाठ स्क्रीन पर रखा गया है।`,
  },
  mr: {
    listen: "ऐका",
    stop: "थांबवा",
    replay: "पुन्हा ऐका",
    unsupported: "या ब्राउझरमध्ये आवाज प्लेबॅक उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.",
    noVoice: (locale) =>
      `तुमच्या ब्राउझरमध्ये ${locale} आवाज उपलब्ध नाही. कृपया स्क्रीनवरील मजकूर वाचा.`,
    exactUnavailable: (locale) =>
      `या डिव्हाइसवर अचूक भारतीय आवाज (${locale}) उपलब्ध नाही. दुसरा कोणताही उच्चार आपोआप वापरला गेला नाही. कृपया स्क्रीनवरील मजकूर वाचा किंवा उपलब्ध आवाज निवडा.`,
    failed: "आवाज वाजवता आला नाही. कृपया पुन्हा प्रयत्न करा किंवा मजकूर वाचा.",
    voiceLabel: "आवाज",
    autoVoice: (locale) => `आपोआप (फक्त अचूक ${locale})`,
    nonIndianFallback: (voiceName, matchedLang, requestedLocale) =>
      `निवडलेला ब्राउझर आवाज "${voiceName}" (${matchedLang}) वापरला जात आहे; हा भारतीय (${requestedLocale}) आवाज नाही.`,
    translationMissing: (preferredLabel) =>
      `या मजकुराचे ${preferredLabel} भाषांतर उपलब्ध नाही. मूळ इंग्रजी मजकूर स्क्रीनवर ठेवला आहे.`,
  },
};

const LANG_DISPLAY_NAME: Record<Language, string> = {
  en: "English",
  hi: "Hindi (हिंदी)",
  mr: "Marathi (मराठी)",
};

export default function SpeakButton({
  text,
  language: explicitLanguage,
  preferredLanguage,
  label,
  compact = false,
  showVoiceSelector = false,
}: SpeakButtonProps) {
  const { language: ctxLanguage } = useLanguage();
  const effectivePreferred = preferredLanguage ?? explicitLanguage ?? ctxLanguage;
  const resolved = resolveTextSpeechLanguage(text, effectivePreferred);
  // Use the actual language of the text so English is never sent to hi-IN/mr-IN TTS.
  const playbackLang: Language =
    explicitLanguage && !resolved.translationMissing
      ? explicitLanguage
      : resolved.contentLanguage;
  const requestedLocale = toSpeechLocale(playbackLang);
  const uiCopy = LABELS[effectivePreferred];
  const selectId = useId();
  const [speaking, setSpeaking] = useState(false);
  const [hasPlayed, setHasPlayed] = useState(false);
  const [notice, setNotice] = useState("");
  const [selectedVoiceURI, setSelectedVoiceURI] = useState<string>("");
  const [capability, setCapability] = useState(() => getSpeechCapability(playbackLang));

  useEffect(() => {
    const refresh = () => {
      setCapability(getSpeechCapability(playbackLang, selectedVoiceURI || null));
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
  }, [playbackLang, selectedVoiceURI]);

  if (!text.trim()) return null;

  const translationNotice = resolved.translationMissing
    ? uiCopy.translationMissing(LANG_DISPLAY_NAME[effectivePreferred])
    : "";

  function handleToggle() {
    if (speaking) {
      stopSpeaking();
      setSpeaking(false);
      return;
    }

    setNotice("");
    const started = speakText(text, playbackLang, {
      preferredVoiceURI: selectedVoiceURI || null,
      allowNonIndianFallback: false,
      onStart: (match: VoiceMatch) => {
        setSpeaking(true);
        setHasPlayed(true);
        if (
          match.matchKind === "same_language_other_region" &&
          match.voice &&
          match.matchedLang
        ) {
          setNotice(
            uiCopy.nonIndianFallback(match.voice.name, match.matchedLang, requestedLocale),
          );
        }
      },
      onEnd: () => {
        setSpeaking(false);
      },
      onError: (reason) => {
        setSpeaking(false);
        if (reason === "browser_unsupported") {
          setNotice(uiCopy.unsupported);
        } else if (reason === "exact_indian_voice_unavailable") {
          setNotice(uiCopy.exactUnavailable(requestedLocale));
        } else if (reason === "voice_unavailable_for_language") {
          setNotice(uiCopy.noVoice(requestedLocale));
        } else {
          setNotice(uiCopy.failed);
        }
      },
    });
    if (!started) {
      setSpeaking(false);
    }
  }

  const buttonText = speaking
    ? uiCopy.stop
    : hasPlayed
      ? uiCopy.replay
      : label ?? uiCopy.listen;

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
            <span>{uiCopy.voiceLabel}:</span>
            <select
              id={selectId}
              className="citizen-page__select"
              style={{ width: "auto", padding: "3px 6px", fontSize: "0.76rem" }}
              value={selectedVoiceURI}
              onChange={(event) => setSelectedVoiceURI(event.target.value)}
            >
              <option value="">{uiCopy.autoVoice(requestedLocale)}</option>
              {capability.availableVoices.map((voice) => (
                <option key={voice.voiceURI || voice.name} value={voice.voiceURI || voice.name}>
                  {voice.name} ({voice.lang})
                </option>
              ))}
            </select>
          </label>
        )}
      </span>
      {translationNotice && (
        <small role="status" style={{ color: "#475569", fontSize: "0.75rem", lineHeight: 1.35 }}>
          {translationNotice}
        </small>
      )}
      {notice && (
        <small role="status" style={{ color: "#92400e", fontSize: "0.76rem", lineHeight: 1.35 }}>
          {notice}
        </small>
      )}
    </span>
  );
}
