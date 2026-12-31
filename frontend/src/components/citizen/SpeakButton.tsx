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
    unavailableLabel: (locale: string) => string;
    failed: string;
    voiceLabel: string;
    autoVoice: (locale: string) => string;
    autoMatchedVoice: (voiceName: string, matchedLang: string) => string;
    translationMissing: (preferredLabel: string) => string;
  }
> = {
  en: {
    listen: "Listen",
    stop: "Stop",
    replay: "Replay",
    unavailableLabel: (locale) => `Playback unavailable (no ${locale} language voice installed)`,
    failed: "Could not play audio. Try again or read the text shown on screen.",
    voiceLabel: "Voice",
    autoVoice: (locale) => `Auto (prefer ${locale})`,
    autoMatchedVoice: (voiceName, matchedLang) => `Auto: ${voiceName} (${matchedLang})`,
    translationMissing: (preferredLabel) =>
      `No ${preferredLabel} translation is available for this text. Original English text is kept on screen.`,
  },
  hi: {
    listen: "सुनें",
    stop: "रोकें",
    replay: "फिर से सुनें",
    unavailableLabel: (locale) => `ऑडियो उपलब्ध नहीं (${locale} भाषा की आवाज़ इंस्टॉल नहीं है)`,
    failed: "ऑडियो चलाया नहीं जा सका। कृपया फिर कोशिश करें या पाठ पढ़ें।",
    voiceLabel: "आवाज़",
    autoVoice: (locale) => `स्वतः (प्राथमिकता ${locale})`,
    autoMatchedVoice: (voiceName, matchedLang) => `स्वतः: ${voiceName} (${matchedLang})`,
    translationMissing: (preferredLabel) =>
      `इस पाठ का ${preferredLabel} अनुवाद उपलब्ध नहीं है। मूल अंग्रेज़ी पाठ स्क्रीन पर रखा गया है।`,
  },
  mr: {
    listen: "ऐका",
    stop: "थांबवा",
    replay: "पुन्हा ऐका",
    unavailableLabel: (locale) => `आवाज उपलब्ध नाही (${locale} भाषेचा आवाज उपलब्ध नाही)`,
    failed: "आवाज वाजवता आला नाही. कृपया पुन्हा प्रयत्न करा किंवा मजकूर वाचा.",
    voiceLabel: "आवाज",
    autoVoice: (locale) => `आपोआप (प्राधान्य ${locale})`,
    autoMatchedVoice: (voiceName, matchedLang) => `आपोआप: ${voiceName} (${matchedLang})`,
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

  const playbackUnavailable = !capability.supported || !capability.hasAnyLanguageVoice;

  const translationNotice = resolved.translationMissing
    ? uiCopy.translationMissing(LANG_DISPLAY_NAME[effectivePreferred])
    : "";

  const autoVoiceOptionLabel =
    capability.voiceName && capability.matchedLang
      ? uiCopy.autoMatchedVoice(capability.voiceName, capability.matchedLang)
      : uiCopy.autoVoice(requestedLocale);

  function handleToggle() {
    if (speaking) {
      stopSpeaking();
      setSpeaking(false);
      return;
    }

    if (playbackUnavailable) {
      return;
    }

    setNotice("");
    const started = speakText(text, playbackLang, {
      preferredVoiceURI: selectedVoiceURI || null,
      onStart: () => {
        setSpeaking(true);
        setHasPlayed(true);
      },
      onEnd: () => {
        setSpeaking(false);
      },
      onError: (reason) => {
        setSpeaking(false);
        if (reason === "playback_failed") {
          setNotice(uiCopy.failed);
        } else {
          setCapability(getSpeechCapability(playbackLang, selectedVoiceURI || null));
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

  const buttonAriaLabel =
    playbackUnavailable && !speaking
      ? `${buttonText} — ${uiCopy.unavailableLabel(requestedLocale)}`
      : buttonText;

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
          disabled={playbackUnavailable && !speaking}
          aria-label={buttonAriaLabel}
          aria-pressed={speaking}
          title={
            playbackUnavailable && !speaking
              ? uiCopy.unavailableLabel(requestedLocale)
              : capability.voiceName && capability.matchedLang
                ? `${capability.voiceName} (${capability.matchedLang})`
                : undefined
          }
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            padding: compact ? "3px 8px" : "5px 10px",
            borderRadius: 8,
            border: playbackUnavailable && !speaking ? "1px solid #e2e8f0" : "1px solid #bfdbfe",
            background:
              playbackUnavailable && !speaking
                ? "#f8fafc"
                : speaking
                  ? "#dbeafe"
                  : "#fff",
            color: playbackUnavailable && !speaking ? "#64748b" : "#1e40af",
            cursor: playbackUnavailable && !speaking ? "not-allowed" : "pointer",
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
        {!showVoiceSelector && capability.voiceName && capability.matchedLang && (
          <span
            style={{
              fontSize: compact ? "0.69rem" : "0.73rem",
              color: "#64748b",
              lineHeight: 1.25,
            }}
          >
            {capability.voiceName} ({capability.matchedLang})
          </span>
        )}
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
              <option value="">{autoVoiceOptionLabel}</option>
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
        <small role="status" style={{ color: "#475569", fontSize: "0.75rem", lineHeight: 1.35 }}>
          {notice}
        </small>
      )}
    </span>
  );
}
