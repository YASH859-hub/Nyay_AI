import type { Language } from "../i18n/translations";

export type SpeechLocale = "mr-IN" | "hi-IN" | "en-IN";

export type VoiceMatchKind = "exact_indian" | "same_language_other_region" | "none";

export type VoiceMatch = {
  voice: SpeechSynthesisVoice | null;
  matchKind: VoiceMatchKind;
  matchedLang: string | null;
};

export type TextSpeechLanguageResolution = {
  contentLanguage: Language;
  preferredLanguage: Language;
  translationMissing: boolean;
  source:
    | "devanagari_preferred"
    | "devanagari_heuristic"
    | "latin_english"
    | "preferred_fallback";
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
    | "exact_indian_voice_unavailable"
    | "using_non_indian_fallback_voice";
};

const DEVANAGARI_RE = /[\u0900-\u097F]/g;
const LATIN_LETTER_RE = /[A-Za-z]/g;
const MARATHI_MARKERS = [
  "\u0933", // ळ
  "आहे",
  "आहेत",
  "नाही",
  "तक्रार",
  "पाणी",
  "कृपया",
  "दुरुस्ती",
  "सुटली",
  "मान्य",
  "तुमच्या",
  "तुमची",
  "पुन्हा",
  "ऐका",
  "थांबवा",
  "पाइपलाइन",
];

export function toSpeechLocale(language: Language): SpeechLocale {
  if (language === "mr") return "mr-IN";
  if (language === "hi") return "hi-IN";
  return "en-IN";
}

function normalizeLangTag(lang: string): string {
  return lang.trim().replace(/_/g, "-").toLowerCase();
}

/**
 * Determine the actual language of text passed to TTS without inventing translations.
 * - Devanagari text preserves a citizen's Marathi/Hindi preference (or uses Marathi cues).
 * - Latin-only English text stays `"en"` and sets `translationMissing: true` when the
 *   preferred/grievance language is Hindi or Marathi so English is never fed to hi-IN/mr-IN TTS.
 */
export function resolveTextSpeechLanguage(
  text: string,
  preferredLanguage: Language,
): TextSpeechLanguageResolution {
  const devanagariCount = (text.match(DEVANAGARI_RE) ?? []).length;
  const latinCount = (text.match(LATIN_LETTER_RE) ?? []).length;

  if (devanagariCount > 0 && devanagariCount >= latinCount * 0.25) {
    if (preferredLanguage === "mr" || preferredLanguage === "hi") {
      return {
        contentLanguage: preferredLanguage,
        preferredLanguage,
        translationMissing: false,
        source: "devanagari_preferred",
      };
    }
    const looksMarathi = MARATHI_MARKERS.some((marker) => text.includes(marker));
    return {
      contentLanguage: looksMarathi ? "mr" : "hi",
      preferredLanguage,
      translationMissing: false,
      source: "devanagari_heuristic",
    };
  }

  if (latinCount > 0 && devanagariCount === 0) {
    return {
      contentLanguage: "en",
      preferredLanguage,
      translationMissing: preferredLanguage === "mr" || preferredLanguage === "hi",
      source: "latin_english",
    };
  }

  return {
    contentLanguage: preferredLanguage,
    preferredLanguage,
    translationMissing: false,
    source: "preferred_fallback",
  };
}

function getSynth(): SpeechSynthesis | null {
  if (typeof window === "undefined") return null;
  if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {
    return null;
  }
  return window.speechSynthesis;
}

/**
 * List browser voices compatible with the requested language, sorted with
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

export type MatchVoiceOptions = {
  /**
   * When true (default), auto-selection prefers an exact Indian voice
   * (`en-IN`, `hi-IN`, or `mr-IN`) and falls back to another regional voice
   * of the same base language (e.g. `en-US` for English) if unavailable.
   * Never falls back across languages.
   * An explicit `preferredVoiceURI` chosen by the user is honored only within
   * the same base language.
   */
  allowNonIndianFallback?: boolean;
};

export function matchBestVoice(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
  preferredVoiceURI?: string | null,
  options: MatchVoiceOptions = {},
): VoiceMatch {
  const target = toSpeechLocale(language).toLowerCase();
  const candidates = listVoicesForLanguage(voices, language);
  const allowNonIndianFallback = options.allowNonIndianFallback ?? true;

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

  const exact = candidates.find((v) => normalizeLangTag(v.lang) === target) ?? null;
  if (exact) {
    return {
      voice: exact,
      matchKind: "exact_indian",
      matchedLang: exact.lang,
    };
  }

  if (allowNonIndianFallback && candidates[0]) {
    return {
      voice: candidates[0],
      matchKind: "same_language_other_region",
      matchedLang: candidates[0].lang,
    };
  }

  return { voice: null, matchKind: "none", matchedLang: null };
}

export function findBestVoice(
  voices: readonly SpeechSynthesisVoice[],
  language: Language,
  preferredVoiceURI?: string | null,
  options: MatchVoiceOptions = {},
): SpeechSynthesisVoice | null {
  return matchBestVoice(voices, language, preferredVoiceURI, options).voice;
}

export function getSpeechCapability(
  language: Language,
  preferredVoiceURI?: string | null,
  options: MatchVoiceOptions = {},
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
  const match = matchBestVoice(voices, language, preferredVoiceURI, options);

  if (!match.voice) {
    return {
      supported: true,
      hasExactVoice: false,
      hasAnyLanguageVoice: availableVoices.length > 0,
      matchKind: "none",
      voiceName: null,
      matchedLang: null,
      requestedLocale,
      availableVoices,
      fallbackReason:
        availableVoices.length > 0
          ? "exact_indian_voice_unavailable"
          : "voice_unavailable_for_language",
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
  allowNonIndianFallback?: boolean;
  onStart?: (match: VoiceMatch) => void;
  onEnd?: () => void;
  onError?: (
    reason:
      | "browser_unsupported"
      | "voice_unavailable_for_language"
      | "exact_indian_voice_unavailable"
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
  const available = listVoicesForLanguage(voices, language);
  const match = matchBestVoice(voices, language, callbacks.preferredVoiceURI, {
    allowNonIndianFallback: callbacks.allowNonIndianFallback ?? true,
  });

  if (!match.voice) {
    // Never fall back across languages.
    callbacks.onError?.(
      available.length > 0
        ? "exact_indian_voice_unavailable"
        : "voice_unavailable_for_language",
    );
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
