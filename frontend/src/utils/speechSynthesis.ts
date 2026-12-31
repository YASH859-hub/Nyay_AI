import type { Language } from "../i18n/translations";

export type SpeechLocale = "mr-IN" | "hi-IN" | "en-IN";

export type SpeechCapability = {
  supported: boolean;
  hasExactVoice: boolean;
  voiceName: string | null;
  requestedLocale: SpeechLocale;
  fallbackReason:
    | "none"
    | "browser_unsupported"
    | "voice_unavailable_for_language";
};

export function toSpeechLocale(language: Language): SpeechLocale {
  if (language === "mr") return "mr-IN";
  if (language === "hi") return "hi-IN";
  return "en-IN";
}

function getSynth(): SpeechSynthesis | null {
  if (typeof window === "undefined") return null;
  if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {
    return null;
  }
  return window.speechSynthesis;
}

export function findBestVoice(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
): SpeechSynthesisVoice | null {
  const target = toSpeechLocale(language).toLowerCase();
  const baseLang = language.toLowerCase();

  const exact = voices.find((v) => v.lang.toLowerCase() === target);
  if (exact) return exact;

  const sameLang = voices.find((v) =>
    v.lang.toLowerCase().startsWith(`${baseLang}-`) || v.lang.toLowerCase() === baseLang,
  );
  return sameLang ?? null;
}

export function getSpeechCapability(language: Language): SpeechCapability {
  const requestedLocale = toSpeechLocale(language);
  const synth = getSynth();
  if (!synth) {
    return {
      supported: false,
      hasExactVoice: false,
      voiceName: null,
      requestedLocale,
      fallbackReason: "browser_unsupported",
    };
  }

  const voices = synth.getVoices();
  const matched = findBestVoice(voices, language);
  if (!matched) {
    return {
      supported: true,
      hasExactVoice: false,
      voiceName: null,
      requestedLocale,
      fallbackReason: "voice_unavailable_for_language",
    };
  }

  return {
    supported: true,
    hasExactVoice: true,
    voiceName: matched.name,
    requestedLocale,
    fallbackReason: "none",
  };
}

export type SpeakCallbacks = {
  onStart?: () => void;
  onEnd?: () => void;
  onError?: (reason: "browser_unsupported" | "voice_unavailable_for_language" | "playback_failed") => void;
};

export function stopSpeaking(): void {
  const synth = getSynth();
  if (synth && (synth.speaking || synth.pending)) {
    synth.cancel();
  }
}

export function speakText(
  text: string,
  language: Language,
  callbacks: SpeakCallbacks = {},
): boolean {
  const cleaned = text.replace(/\s+/g, " ").trim();
  if (!cleaned) return false;

  const synth = getSynth();
  if (!synth) {
    callbacks.onError?.("browser_unsupported");
    return false;
  }

  synth.cancel();
  const utterance = new SpeechSynthesisUtterance(cleaned);
  utterance.lang = toSpeechLocale(language);
  utterance.rate = 0.95;

  const voices = synth.getVoices();
  const matched = findBestVoice(voices, language);
  if (matched) {
    utterance.voice = matched;
  } else if (voices.length > 0) {
    // Be honest with the citizen when the browser has loaded voices but lacks one for this language.
    callbacks.onError?.("voice_unavailable_for_language");
    return false;
  }

  utterance.onstart = () => callbacks.onStart?.();
  utterance.onend = () => callbacks.onEnd?.();
  utterance.onerror = () => callbacks.onError?.("playback_failed");

  try {
    synth.speak(utterance);
    return true;
  } catch {
    callbacks.onError?.("playback_failed");
    return false;
  }
}
