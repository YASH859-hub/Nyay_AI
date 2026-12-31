import assert from "node:assert/strict";
import test from "node:test";
import {
  findBestVoice,
  getSpeechCapability,
  listVoicesForLanguage,
  matchBestVoice,
  resolveTextSpeechLanguage,
  speakText,
  toSpeechLocale,
} from "../src/utils/speechSynthesis.js";
import {
  appendSpokenReason,
  isReasonLongEnough,
  MIN_DISPUTE_REASON_LENGTH,
  parseVoiceResolutionDecision,
} from "../src/utils/voiceDecision.js";
import { deriveTitleFromTranscript } from "../src/utils/voiceTitle.js";

test("deriveTitleFromTranscript handles Marathi, Hindi danda, English, and bounds", () => {
  assert.equal(
    deriveTitleFromTranscript("हदगाव मध्ये पाइपलाइन फुटली आहे. त्वरित दुरुस्ती करा."),
    "हदगाव मध्ये पाइपलाइन फुटली आहे",
  );
  assert.equal(
    deriveTitleFromTranscript("सड़क पर गड्ढा है। कृपया मरम्मत करें।"),
    "सड़क पर गड्ढा है",
  );
  assert.equal(
    deriveTitleFromTranscript("broken streetlight near school! Please fix."),
    "Broken streetlight near school",
  );
  assert.equal(deriveTitleFromTranscript("   "), "");

  const longText = "water pipeline leak ".repeat(15);
  const truncated = deriveTitleFromTranscript(longText, 50);
  assert.ok(truncated.length <= 50);
  assert.ok(truncated.endsWith("..."));
});

test("parseVoiceResolutionDecision handles Marathi, Hindi, and English safely", () => {
  const resolvedActions = ["CONFIRM_RESOLUTION", "DISPUTE_RESOLUTION"] as const;
  const closedActions = ["REOPEN_CLOSED_GRIEVANCE"] as const;

  assert.equal(
    parseVoiceResolutionDecision("Yes I accept the resolution", resolvedActions).decision,
    "CONFIRM_RESOLUTION",
  );
  assert.equal(
    parseVoiceResolutionDecision("मला हे समाधान मान्य आहे", resolvedActions).decision,
    "CONFIRM_RESOLUTION",
  );
  assert.equal(
    parseVoiceResolutionDecision("मैं समाधान से सहमत हूं स्वीकार है", resolvedActions).decision,
    "CONFIRM_RESOLUTION",
  );

  // Negated "not resolved" must NEVER match CONFIRM_RESOLUTION
  assert.equal(
    parseVoiceResolutionDecision("The issue is not resolved, still leaking", resolvedActions).decision,
    "DISPUTE_RESOLUTION",
  );
  assert.equal(
    parseVoiceResolutionDecision("समस्या सुटली नाही", resolvedActions).decision,
    "DISPUTE_RESOLUTION",
  );
  assert.equal(
    parseVoiceResolutionDecision("समस्या अभी भी ठीक नहीं हुई", resolvedActions).decision,
    "DISPUTE_RESOLUTION",
  );

  assert.equal(
    parseVoiceResolutionDecision("Please reopen this grievance", closedActions).decision,
    "REOPEN_CLOSED_GRIEVANCE",
  );
  assert.equal(
    parseVoiceResolutionDecision("तक्रार पुन्हा उघडा", closedActions).decision,
    "REOPEN_CLOSED_GRIEVANCE",
  );

  // Ambiguous / conflicting or empty must stay UNCLEAR
  assert.equal(
    parseVoiceResolutionDecision("I accept but it is not resolved", resolvedActions).decision,
    "UNCLEAR",
  );
  assert.equal(
    parseVoiceResolutionDecision("hello", resolvedActions).decision,
    "UNCLEAR",
  );
  assert.equal(
    parseVoiceResolutionDecision("   ", resolvedActions).decision,
    "UNCLEAR",
  );
});

test("toSpeechLocale and matchBestVoice prefer exact Indian locales and never mislabel other accents", () => {
  assert.equal(toSpeechLocale("mr"), "mr-IN");
  assert.equal(toSpeechLocale("hi"), "hi-IN");
  assert.equal(toSpeechLocale("en"), "en-IN");

  const fakeVoices = [
    { name: "English US", lang: "en-US", voiceURI: "en-us", localService: true },
    { name: "English GB", lang: "en-GB", voiceURI: "en-gb", localService: true },
    { name: "English India Cloud", lang: "en-IN", voiceURI: "en-in-cloud", localService: false },
    { name: "English India Local", lang: "en_IN", voiceURI: "en-in-local", localService: true },
    { name: "Hindi Generic", lang: "hi", voiceURI: "hi-generic", localService: true },
    { name: "Hindi India", lang: "hi-IN", voiceURI: "hi-in", localService: true },
  ] as SpeechSynthesisVoice[];

  // Exact Indian locale beats earlier non-Indian voices; localService beats cloud tie
  const enMatch = matchBestVoice(fakeVoices, "en");
  assert.equal(enMatch.voice?.name, "English India Local");
  assert.equal(enMatch.matchKind, "exact_indian");
  assert.equal(enMatch.matchedLang, "en_IN");

  const hiMatch = matchBestVoice(fakeVoices, "hi");
  assert.equal(hiMatch.voice?.name, "Hindi India");
  assert.equal(hiMatch.matchKind, "exact_indian");

  // Missing Marathi voice fails honestly
  const mrMatch = matchBestVoice(fakeVoices, "mr");
  assert.equal(mrMatch.voice, null);
  assert.equal(mrMatch.matchKind, "none");
  assert.equal(findBestVoice(fakeVoices, "mr"), null);

  // Same-language fallback is allowed by default when exact Indian locale is missing,
  // while never mislabeling the voice as Indian.
  const nonIndianOnly = [
    { name: "English US", lang: "en-US", voiceURI: "en-us", localService: true },
  ] as SpeechSynthesisVoice[];
  const enFallback = matchBestVoice(nonIndianOnly, "en");
  assert.equal(enFallback.voice?.name, "English US");
  assert.equal(enFallback.matchKind, "same_language_other_region");
  assert.equal(enFallback.matchedLang, "en-US");

  // Strict opt-out remains available if explicitly requested.
  const enStrict = matchBestVoice(nonIndianOnly, "en", null, {
    allowNonIndianFallback: false,
  });
  assert.equal(enStrict.voice, null);
  assert.equal(enStrict.matchKind, "none");

  // Never fall back across languages (e.g. en-US must never be used for hi or mr).
  assert.equal(matchBestVoice(nonIndianOnly, "hi").voice, null);
  assert.equal(matchBestVoice(nonIndianOnly, "hi").matchKind, "none");
  assert.equal(matchBestVoice(nonIndianOnly, "mr").voice, null);
  assert.equal(matchBestVoice(nonIndianOnly, "mr").matchKind, "none");

  // Explicit preferred voice URI respected only within same language
  assert.equal(
    matchBestVoice(fakeVoices, "en", "en-us").voice?.name,
    "English US",
  );
  assert.equal(
    matchBestVoice(fakeVoices, "en", "en-us").matchKind,
    "same_language_other_region",
  );
  assert.equal(
    matchBestVoice(fakeVoices, "en", "hi-in").voice?.name,
    "English India Local",
  );

  // Exact Indian voice ordered first in selector list
  assert.deepEqual(
    listVoicesForLanguage(fakeVoices, "hi").map((v) => v.name),
    ["Hindi India", "Hindi Generic"],
  );

  // Empty browser voice list reports missing voice cleanly
  assert.equal(matchBestVoice([], "en").matchKind, "none");
  assert.equal(matchBestVoice([], "hi").matchKind, "none");
  assert.equal(matchBestVoice([], "mr").matchKind, "none");
});

test("matchBestVoice supports exact Marathi (mr-IN), same-language hi/mr regional fallback, and refuses cross-language fallback", () => {
  const withMarathi = [
    { name: "Marathi India", lang: "mr-IN", voiceURI: "mr-in", localService: true },
  ] as SpeechSynthesisVoice[];
  const match = matchBestVoice(withMarathi, "mr");
  assert.equal(match.voice?.name, "Marathi India");
  assert.equal(match.matchKind, "exact_indian");
  assert.equal(match.matchedLang, "mr-IN");

  // Marathi-only device must not fall back to Marathi for Hindi or English
  assert.equal(matchBestVoice(withMarathi, "hi").voice, null);
  assert.equal(matchBestVoice(withMarathi, "en").voice, null);

  // Same-language regional fallback for Hindi and Marathi when exact -IN is missing
  const regionalHiMr = [
    { name: "Hindi Generic", lang: "hi", voiceURI: "hi-gen", localService: true },
    { name: "Hindi Regional", lang: "hi_FJ", voiceURI: "hi-fj", localService: false },
    { name: "Marathi Generic", lang: "mr", voiceURI: "mr-gen", localService: true },
  ] as SpeechSynthesisVoice[];

  const origWindow = (globalThis as { window?: unknown }).window;
  const origUtterance = (globalThis as { SpeechSynthesisUtterance?: unknown })
    .SpeechSynthesisUtterance;

  class FakeUtterance {
    text: string;
    lang = "";
    rate = 1;
    voice: SpeechSynthesisVoice | null = null;
    onstart: (() => void) | null = null;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(text: string) {
      this.text = text;
    }
  }

  const spoken: FakeUtterance[] = [];
  (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
    FakeUtterance;
  (globalThis as { window?: unknown }).window = {
    speechSynthesis: {
      speaking: false,
      pending: false,
      cancel() {},
      getVoices() {
        return regionalHiMr;
      },
      speak(u: FakeUtterance) {
        spoken.push(u);
        u.onstart?.();
      },
    },
  };

  try {
    const hiCap = getSpeechCapability("hi");
    assert.equal(hiCap.hasExactVoice, false);
    assert.equal(hiCap.hasAnyLanguageVoice, true);
    assert.equal(hiCap.matchKind, "same_language_other_region");
    assert.equal(hiCap.voiceName, "Hindi Generic");
    assert.equal(hiCap.matchedLang, "hi");
    assert.equal(speakText("सड़क की मरम्मत पूरी हो गई है।", "hi"), true);
    assert.equal(spoken[0].voice?.lang, "hi");

    const mrCap = getSpeechCapability("mr");
    assert.equal(mrCap.hasExactVoice, false);
    assert.equal(mrCap.hasAnyLanguageVoice, true);
    assert.equal(mrCap.matchKind, "same_language_other_region");
    assert.equal(mrCap.voiceName, "Marathi Generic");
    assert.equal(mrCap.matchedLang, "mr");
    assert.equal(speakText("पाण्याची पाइपलाइन फुटली आहे.", "mr"), true);
    assert.equal(spoken[1].voice?.lang, "mr");

    // English must NOT fall back to Hindi or Marathi voices
    const enCap = getSpeechCapability("en");
    assert.equal(enCap.hasAnyLanguageVoice, false);
    assert.equal(enCap.voiceName, null);
    assert.equal(speakText("Water supply restored.", "en"), false);
    assert.equal(spoken.length, 2);
  } finally {
    (globalThis as { window?: unknown }).window = origWindow;
    (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
      origUtterance;
  }
});

test("resolveTextSpeechLanguage follows grievance/detected language and flags missing translations", () => {
  // Marathi Devanagari stays Marathi
  const mrRes = resolveTextSpeechLanguage("पाण्याची पाइपलाइन फुटली आहे.", "mr");
  assert.equal(mrRes.contentLanguage, "mr");
  assert.equal(mrRes.translationMissing, false);

  // Hindi Devanagari stays Hindi
  const hiRes = resolveTextSpeechLanguage("सड़क की मरम्मत पूरी हो गई है।", "hi");
  assert.equal(hiRes.contentLanguage, "hi");
  assert.equal(hiRes.translationMissing, false);

  // Devanagari text on English UI still detects Marathi vs Hindi heuristically
  assert.equal(
    resolveTextSpeechLanguage("पाण्याची पाइपलाइन फुटली आहे.", "en").contentLanguage,
    "mr",
  );
  assert.equal(
    resolveTextSpeechLanguage("सड़क की मरम्मत पूरी हो गई है।", "en").contentLanguage,
    "hi",
  );

  // English officer resolution on a Marathi/Hindi grievance stays English and flags missing translation
  const enOnMr = resolveTextSpeechLanguage(
    "Replaced the burst water pipeline section and restored supply.",
    "mr",
  );
  assert.equal(enOnMr.contentLanguage, "en");
  assert.equal(enOnMr.translationMissing, true);

  const enOnHi = resolveTextSpeechLanguage(
    "Replaced the burst water pipeline section and restored supply.",
    "hi",
  );
  assert.equal(enOnHi.contentLanguage, "en");
  assert.equal(enOnHi.translationMissing, true);

  // English on English grievance stays English with no missing-translation notice
  const enOnEn = resolveTextSpeechLanguage(
    "Replaced the burst water pipeline section and restored supply.",
    "en",
  );
  assert.equal(enOnEn.contentLanguage, "en");
  assert.equal(enOnEn.translationMissing, false);
});

test("Saathi welcome SpeakButton allows same-language en-US fallback, prefers en-IN, and never falls back across languages", () => {
  const saathiWelcome =
    "Hello! I am Saathi. Describe or speak your problem — I will automatically fill your grievance title, category, and location so you can simply review and confirm.";

  const origWindow = (globalThis as { window?: unknown }).window;
  const origUtterance = (globalThis as { SpeechSynthesisUtterance?: unknown })
    .SpeechSynthesisUtterance;

  class FakeUtterance {
    text: string;
    lang = "";
    rate = 1;
    voice: SpeechSynthesisVoice | null = null;
    onstart: (() => void) | null = null;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(text: string) {
      this.text = text;
    }
  }

  const spokenUtterances: FakeUtterance[] = [];
  const startMatches: Array<{ matchKind: string; matchedLang: string | null }> = [];
  let voices: SpeechSynthesisVoice[] = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
    FakeUtterance;
  (globalThis as { window?: unknown }).window = {
    speechSynthesis: {
      speaking: false,
      pending: false,
      cancel() {},
      getVoices() {
        return voices;
      },
      speak(u: FakeUtterance) {
        spokenUtterances.push(u);
        u.onstart?.();
      },
    },
  };

  try {
    // 1. Only Microsoft David (en-US) installed -> allows same-language fallback without mislabeling as Indian
    const fallbackCap = getSpeechCapability("en");
    assert.equal(fallbackCap.hasExactVoice, false);
    assert.equal(fallbackCap.hasAnyLanguageVoice, true);
    assert.equal(fallbackCap.matchKind, "same_language_other_region");
    assert.equal(fallbackCap.voiceName, "Microsoft David - English (United States)");
    assert.equal(fallbackCap.matchedLang, "en-US");

    const errors: string[] = [];
    const started = speakText(saathiWelcome, "en", {
      onStart: (m) => startMatches.push({ matchKind: m.matchKind, matchedLang: m.matchedLang }),
      onError: (reason) => errors.push(reason),
    });
    assert.equal(started, true);
    assert.equal(spokenUtterances.length, 1);
    assert.deepEqual(errors, []);
    assert.equal(spokenUtterances[0].voice?.lang, "en-US");
    assert.equal(spokenUtterances[0].lang, "en-US");
    assert.deepEqual(startMatches, [
      { matchKind: "same_language_other_region", matchedLang: "en-US" },
    ]);

    // 2. With only English installed, Marathi and Hindi playback remain unavailable (no cross-language fallback)
    const mrCap = getSpeechCapability("mr");
    assert.equal(mrCap.hasExactVoice, false);
    assert.equal(mrCap.hasAnyLanguageVoice, false);
    assert.equal(mrCap.voiceName, null);
    assert.equal(mrCap.fallbackReason, "voice_unavailable_for_language");

    const mrErrors: string[] = [];
    assert.equal(
      speakText("पाण्याची पाइपलाइन फुटली आहे.", "mr", {
        onError: (reason) => mrErrors.push(reason),
      }),
      false,
    );
    assert.equal(spokenUtterances.length, 1);
    assert.deepEqual(mrErrors, ["voice_unavailable_for_language"]);

    const hiErrors: string[] = [];
    assert.equal(
      speakText("सड़क की मरम्मत पूरी हो गई है।", "hi", {
        onError: (reason) => hiErrors.push(reason),
      }),
      false,
    );
    assert.equal(spokenUtterances.length, 1);
    assert.deepEqual(hiErrors, ["voice_unavailable_for_language"]);

    // 3. When exact en-IN voice IS installed -> prefers exact en-IN voice
    voices = [
      ...voices,
      {
        name: "Microsoft Heera - English (India)",
        lang: "en-IN",
        voiceURI: "Microsoft Heera - English (India)",
        localService: true,
      } as SpeechSynthesisVoice,
    ];
    const indianCap = getSpeechCapability("en");
    assert.equal(indianCap.hasExactVoice, true);
    assert.equal(indianCap.voiceName, "Microsoft Heera - English (India)");
    assert.equal(indianCap.matchedLang, "en-IN");

    const okErrors: string[] = [];
    const startedWithIndian = speakText(saathiWelcome, "en", {
      onError: (reason) => okErrors.push(reason),
    });
    assert.equal(startedWithIndian, true);
    assert.equal(spokenUtterances.length, 2);
    assert.deepEqual(okErrors, []);
    assert.equal(spokenUtterances[1].voice?.lang, "en-IN");
    assert.equal(spokenUtterances[1].lang, "en-IN");
  } finally {
    (globalThis as { window?: unknown }).window = origWindow;
    (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
      origUtterance;
  }
});

test("appendSpokenReason and isReasonLongEnough support multi-segment voice reasons without weakening min length", () => {
  assert.equal(MIN_DISPUTE_REASON_LENGTH, 10);

  const first = appendSpokenReason("", "dispute");
  assert.equal(first, "dispute");
  assert.equal(isReasonLongEnough(first), false);

  const combined = appendSpokenReason(first, "the water pipeline is still leaking");
  assert.equal(combined, "dispute the water pipeline is still leaking");
  assert.equal(isReasonLongEnough(combined), true);

  // Respects Marathi/Devanagari and max length bounds
  const mrCombined = appendSpokenReason("अमान्य", "पाणी अजूनही गळत आहे");
  assert.equal(mrCombined, "अमान्य पाणी अजूनही गळत आहे");
  assert.equal(isReasonLongEnough(mrCombined), true);

  const capped = appendSpokenReason("a".repeat(20), "b".repeat(20), 25);
  assert.equal(capped.length, 25);
});
