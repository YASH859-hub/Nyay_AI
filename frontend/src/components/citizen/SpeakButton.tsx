import { useEffect, useRef, useState } from "react";
import { Loader2, RotateCcw, Square, Volume2 } from "lucide-react";
import { api } from "../../api/client";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import { speakText, stopSpeaking, toSpeechLocale } from "../../utils/speechSynthesis";

type SpeakButtonProps = {
  text: string;
  language?: Language;
  label?: string;
  compact?: boolean;
};

type SynthesizeResponse = {
  audio_base64: string | null;
  mime_type: string;
  language: string;
  provider: "sarvam" | "unavailable";
  fallback: string | null;
};

const LABELS: Record<
  Language,
  {
    listen: string;
    loading: string;
    stop: string;
    replay: string;
    unsupported: string;
    noVoice: string;
    failed: string;
  }
> = {
  en: {
    listen: "Listen",
    loading: "Loading...",
    stop: "Stop",
    replay: "Replay",
    unsupported: "Voice playback is not supported in this browser. Read the text shown on screen.",
    noVoice: "Your browser does not have an English (en-IN) voice installed. Read the text shown on screen.",
    failed: "Could not play audio. Try again or read the text shown on screen.",
  },
  hi: {
    listen: "सुनें",
    loading: "लोड हो रहा है...",
    stop: "रोकें",
    replay: "फिर से सुनें",
    unsupported: "इस ब्राउज़र में वॉइस प्लेबैक उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    noVoice: "आपके ब्राउज़र में हिंदी (hi-IN) आवाज़ उपलब्ध नहीं है। कृपया स्क्रीन पर लिखा पाठ पढ़ें।",
    failed: "ऑडियो चलाया नहीं जा सका। कृपया फिर कोशिश करें या पाठ पढ़ें।",
  },
  mr: {
    listen: "ऐका",
    loading: "लोड होत आहे...",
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
  const [loading, setLoading] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [hasPlayed, setHasPlayed] = useState(false);
  const [notice, setNotice] = useState("");
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const cachedAudioUrlRef = useRef<{ key: string; url: string } | null>(null);

  function stopAllAudio() {
    stopSpeaking();
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      audioRef.current = null;
    }
  }

  useEffect(() => {
    return () => {
      stopAllAudio();
      if (cachedAudioUrlRef.current) {
        URL.revokeObjectURL(cachedAudioUrlRef.current.url);
        cachedAudioUrlRef.current = null;
      }
    };
  }, []);

  if (!text.trim()) return null;

  function playBrowserFallback() {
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

  function playAudioUrl(url: string) {
    stopAllAudio();
    const audio = new Audio(url);
    audioRef.current = audio;
    audio.onplay = () => {
      setSpeaking(true);
      setHasPlayed(true);
    };
    audio.onended = () => {
      setSpeaking(false);
      audioRef.current = null;
    };
    audio.onerror = () => {
      setSpeaking(false);
      audioRef.current = null;
      playBrowserFallback();
    };
    void audio.play().catch(() => {
      setSpeaking(false);
      audioRef.current = null;
      playBrowserFallback();
    });
  }

  async function handleToggle() {
    if (speaking || loading) {
      stopAllAudio();
      setLoading(false);
      setSpeaking(false);
      return;
    }

    setNotice("");
    const locale = toSpeechLocale(lang);
    const trimmed = text.trim().slice(0, 500);
    const cacheKey = `${locale}|${trimmed}`;

    if (cachedAudioUrlRef.current?.key === cacheKey) {
      playAudioUrl(cachedAudioUrlRef.current.url);
      return;
    }

    setLoading(true);
    try {
      const { data } = await api.post<SynthesizeResponse>("/ai/speech/synthesize", {
        text: trimmed,
        locale,
      });
      if (data.provider === "sarvam" && data.audio_base64) {
        const binary = window.atob(data.audio_base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) {
          bytes[i] = binary.charCodeAt(i);
        }
        const blob = new Blob([bytes], { type: data.mime_type || "audio/wav" });
        const url = URL.createObjectURL(blob);
        if (cachedAudioUrlRef.current) {
          URL.revokeObjectURL(cachedAudioUrlRef.current.url);
        }
        cachedAudioUrlRef.current = { key: cacheKey, url };
        setLoading(false);
        playAudioUrl(url);
        return;
      }
    } catch {
      // Gracefully fall back to browser Web Speech API
    } finally {
      setLoading(false);
    }

    playBrowserFallback();
  }

  const buttonText = loading
    ? copy.loading
    : speaking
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
        onClick={() => void handleToggle()}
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
        {loading ? (
          <Loader2 size={compact ? 11 : 13} aria-hidden="true" className="admin-spin" />
        ) : speaking ? (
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
