import assert from "node:assert/strict";
import test from "node:test";
import {
  findBestVoice,
  listVoicesForLanguage,
  matchBestVoice,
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

  // When only non-Indian English is present, matchKind must NOT claim Indian
  const nonIndianOnly = [
    { name: "English US", lang: "en-US", voiceURI: "en-us", localService: true },
  ] as SpeechSynthesisVoice[];
  const enFallback = matchBestVoice(nonIndianOnly, "en");
  assert.equal(enFallback.voice?.name, "English US");
  assert.equal(enFallback.matchKind, "same_language_other_region");
  assert.equal(enFallback.matchedLang, "en-US");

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

test("matchBestVoice supports exact Marathi (mr-IN) when installed", () => {
  const withMarathi = [
    { name: "Marathi India", lang: "mr-IN", voiceURI: "mr-in", localService: true },
  ] as SpeechSynthesisVoice[];
  const match = matchBestVoice(withMarathi, "mr");
  assert.equal(match.voice?.name, "Marathi India");
  assert.equal(match.matchKind, "exact_indian");
  assert.equal(match.matchedLang, "mr-IN");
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
