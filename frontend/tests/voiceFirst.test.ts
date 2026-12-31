import assert from "node:assert/strict";
import test from "node:test";
import { findBestVoice, toSpeechLocale } from "../src/utils/speechSynthesis.js";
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

test("toSpeechLocale and findBestVoice match exact locale then base language", () => {
  assert.equal(toSpeechLocale("mr"), "mr-IN");
  assert.equal(toSpeechLocale("hi"), "hi-IN");
  assert.equal(toSpeechLocale("en"), "en-IN");

  const fakeVoices = [
    { name: "English US", lang: "en-US" },
    { name: "Hindi India", lang: "hi-IN" },
  ] as SpeechSynthesisVoice[];

  assert.equal(findBestVoice(fakeVoices, "hi")?.name, "Hindi India");
  assert.equal(findBestVoice(fakeVoices, "en")?.name, "English US");
  assert.equal(findBestVoice(fakeVoices, "mr"), null);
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
