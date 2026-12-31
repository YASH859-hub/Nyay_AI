import type { Language } from "../i18n/translations";

export type SpeechLocale = "mr-IN" | "hi-IN" | "en-IN";

export type VoiceMatchKind = "exact_indian" | "same_language_other_region" | "none";

export type VoiceMatch = {
  voice: SpeechSynthesisVoice | null;
  matchKind: VoiceMatchKind;
  matchedLang: string | null;
};

export type SpeechCapability = {
  supported: boolean;
  hasExactVoice: boolean;
  hasAnyLanguageVoice: boolean;
  matchKind: VoiceMatchKind;
  voiceName: string | null;
  matchedLang: string | null;
  requestedLocale: SpeechLocale;
  availableVoices: SpeechSynthesisVoice[];
  fallbackReason:
    | "none"
    | "browser_unsupported"
    | "voice_unavailable_for_language"
    | "using_non_indian_fallback_voice";
};

export function toSpeechLocale(language: Language): SpeechLocale {
  if (language === "mr") return "mr-IN";
  if (language === "hi") return "hi-IN";
  return "en-IN";
}

function normalizeLangTag(lang: string): string {
  return lang.trim().replace(/_/g, "-").toLowerCase();
}

function getSynth(): SpeechSynthesis | null {
  if (typeof window === "undefined") return null;
  if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {
    return null;
  }
  return window.speechSynthesis;
}

/**
 * List browser voices compatible with the citizen's language, sorted with
 * exact Indian locale voices (`en-IN`, `hi-IN`, `mr-IN`) first, then local
 * service voices, then other regional variants of the same base language.
 */
export function listVoicesForLanguage(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
): SpeechSynthesisVoice[] {
  const target = toSpeechLocale(language).toLowerCase();
  const baseLang = language.toLowerCase();

  const matching = voices.filter((voice) => {
    const tag = normalizeLangTag(voice.lang);
    return tag === target || tag === baseLang || tag.startsWith(`${baseLang}-`);
  });

  return [...matching].sort((a, b) => {
    const aExact = normalizeLangTag(a.lang) === target ? 0 : 1;
    const bExact = normalizeLangTag(b.lang) === target ? 0 : 1;
    if (aExact !== bExact) return aExact - bExact;
    const aLocal = a.localService ? 0 : 1;
    const bLocal = b.localService ? 0 : 1;
    if (aLocal !== bLocal) return aLocal - bLocal;
    return a.name.localeCompare(b.name);
  });
}

/**
 * Strictly match a browser voice for the citizen's preferred Indian locale.
 * Prefers exact `en-IN` / `hi-IN` / `mr-IN` voices over other accents of the
 * same base language, and reports `matchKind` honestly so callers never
 * mislabel a non-Indian voice as Indian.
 */
export function matchBestVoice(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
  preferredVoiceURI?: string | null,
): VoiceMatch {
  const target = toSpeechLocale(language).toLowerCase();
  const candidates = listVoicesForLanguage(voices, language);

  if (preferredVoiceURI) {
    const explicit = candidates.find(
      (v) => v.voiceURI === preferredVoiceURI || v.name === preferredVoiceURI,
    );
    if (explicit) {
      const normalized = normalizeLangTag(explicit.lang);
      return {
        voice: explicit,
        matchKind:
          normalized === target ? "exact_indian" : "same_language_other_region",
        matchedLang: explicit.lang,
      };
    }
  }

  const best = candidates[0] ?? null;
  if (!best) {
    return { voice: null, matchKind: "none", matchedLang: null };
  }

  const normalized = normalizeLangTag(best.lang);
  return {
    voice: best,
    matchKind:
      normalized === target ? "exact_indian" : "same_language_other_region",
    matchedLang: best.lang,
  };
}

export function findBestVoice(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
  preferredVoiceURI?: string | null,
): SpeechSynthesisVoice | null {
  return matchBestVoice(voices, language, preferredVoiceURI).voice;
}

export function getSpeechCapability(
  language: Language,
  preferredVoiceURI?: string | null,
): SpeechCapability {
  const requestedLocale = toSpeechLocale(language);
  const synth = getSynth();
  if (!synth) {
    return {
      supported: false,
      hasExactVoice: false,
      hasAnyLanguageVoice: false,
      matchKind: "none",
      voiceName: null,
      matchedLang: null,
      requestedLocale,
      availableVoices: [],
      fallbackReason: "browser_unsupported",
    };
  }

  const voices = synth.getVoices();
  const availableVoices = listVoicesForLanguage(voices, language);
  const match = matchBestVoice(voices, language, preferredVoiceURI);

  if (!match.voice) {
    return {
      supported: true,
      hasExactVoice: false,
      hasAnyLanguageVoice: false,
      matchKind: "none",
      voiceName: null,
      matchedLang: null,
      requestedLocale,
      availableVoices,
      fallbackReason: "voice_unavailable_for_language",
    };
  }

  const hasExactVoice = match.matchKind === "exact_indian";
  return {
    supported: true,
    hasExactVoice,
    hasAnyLanguageVoice: true,
    matchKind: match.matchKind,
    voiceName: match.voice.name,
    matchedLang: match.matchedLang,
    requestedLocale,
    availableVoices,
    fallbackReason: hasExactVoice ? "none" : "using_non_indian_fallback_voice",
  };
}

export type SpeakCallbacks = {
  preferredVoiceURI?: string | null;
  onStart?: (match: VoiceMatch) => void;
  onEnd?: () => void;
  onError?: (
    reason:
      | "browser_unsupported"
      | "voice_unavailable_for_language"
      | "playback_failed",
  ) => void;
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
  const voices = synth.getVoices();
  const match = matchBestVoice(voices, language, callbacks.preferredVoiceURI);

  if (!match.voice) {
    // Refuse to claim playback works when no voice for this language is installed.
    callbacks.onError?.("voice_unavailable_for_language");
    return false;
  }

  const utterance = new SpeechSynthesisUtterance(cleaned);
  utterance.voice = match.voice;
  utterance.lang = match.voice.lang;
  utterance.rate = 0.95;

  utterance.onstart = () => callbacks.onStart?.(match);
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
