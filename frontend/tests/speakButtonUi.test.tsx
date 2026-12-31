import assert from "node:assert/strict";
import test from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import SpeakButton from "../src/components/citizen/SpeakButton";
import { LanguageProvider } from "../src/i18n/LanguageContext";
import type { Language } from "../src/i18n/translations";

class FakeUtterance {
  text: string;
  constructor(text: string) {
    this.text = text;
  }
}

function withSpeechEnv(
  uiLanguage: Language,
  voices: SpeechSynthesisVoice[],
  fn: () => void,
) {
  const origWindow = (globalThis as { window?: unknown }).window;
  const origLocalStorage = (globalThis as { localStorage?: unknown }).localStorage;
  const origUtterance = (globalThis as { SpeechSynthesisUtterance?: unknown })
    .SpeechSynthesisUtterance;

  (globalThis as { localStorage?: unknown }).localStorage = {
    getItem(key: string) {
      return key === "nyay-saathi-language" ? uiLanguage : null;
    },
    setItem() {},
    removeItem() {},
  };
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
      speak() {},
      addEventListener() {},
      removeEventListener() {},
    },
  };

  try {
    fn();
  } finally {
    (globalThis as { window?: unknown }).window = origWindow;
    (globalThis as { localStorage?: unknown }).localStorage = origLocalStorage;
    (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
      origUtterance;
  }
}

function renderSpeak(
  uiLanguage: Language,
  props: {
    text: string;
    language?: Language;
    preferredLanguage?: Language;
    showVoiceSelector?: boolean;
    compact?: boolean;
  },
): string {
  return renderToStaticMarkup(
    <LanguageProvider>
      <SpeakButton {...props} />
    </LanguageProvider>,
  );
}

const WARNING_COLOR_RE = /#92400e|#991b1b|#dc2626|#ef4444|#b91c1c|#b45309/i;

test("SpeakButton shows actual en-US voice name/locale with no orange/red warning notice on regional fallback", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  for (const uiLang of ["en", "hi", "mr"] as const) {
    withSpeechEnv(uiLang, enUsOnly, () => {
      const html = renderSpeak(uiLang, {
        text: "Hello! I am Saathi. Please describe your grievance.",
        preferredLanguage: "en",
        showVoiceSelector: true,
      });

      assert.doesNotMatch(html, /disabled=""/, `button should stay enabled for ${uiLang} UI with en-US English text`);
      assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
      assert.doesNotMatch(html, /not an Indian/i);
    });
  }
});

test("SpeakButton compact mode (e.g. Saathi welcome) shows actual voice name/locale in neutral UI without warnings", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("en", enUsOnly, () => {
    const html = renderSpeak("en", {
      text: "Hello! I am Saathi. Describe or speak your problem.",
      preferredLanguage: "en",
      compact: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.match(html, /color:#64748b/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton enables same-language Hindi and Marathi regional fallback with neutral voice display and no warnings", () => {
  const regionalVoices = [
    {
      name: "Hindi Regional",
      lang: "hi",
      voiceURI: "hi-gen",
      localService: true,
    } as SpeechSynthesisVoice,
    {
      name: "Marathi Regional",
      lang: "mr-XX",
      voiceURI: "mr-xx",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("hi", regionalVoices, () => {
    const html = renderSpeak("hi", {
      text: "सड़क की मरम्मत पूरी हो गई है।",
      preferredLanguage: "hi",
      showVoiceSelector: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Hindi Regional \(hi\)/);
    assert.doesNotMatch(html, /Marathi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  withSpeechEnv("mr", regionalVoices, () => {
    const html = renderSpeak("mr", {
      text: "पाण्याची पाइपलाइन फुटली आहे.",
      preferredLanguage: "mr",
      showVoiceSelector: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Marathi Regional \(mr-XX\)/);
    assert.doesNotMatch(html, /Hindi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  // With only Hindi and Marathi installed, English stays disabled with no warning UI
  withSpeechEnv("en", regionalVoices, () => {
    const html = renderSpeak("en", {
      text: "Official resolution text.",
      preferredLanguage: "en",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Hindi Regional|Marathi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton prefers exact en-IN voice and keeps exact name/locale options visible without warnings", () => {
  const mixedVoices = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
    {
      name: "Microsoft Heera - English (India)",
      lang: "en-IN",
      voiceURI: "heera-in",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("en", mixedVoices, () => {
    const html = renderSpeak("en", {
      text: "Water supply has been restored.",
      preferredLanguage: "en",
      showVoiceSelector: true,
    });

    assert.match(html, /Auto: Microsoft Heera - English \(India\) \(en-IN\)/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton disables playback without orange/red alert when no voice exists for Marathi or Hindi", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("mr", enUsOnly, () => {
    const html = renderSpeak("mr", {
      text: "पाण्याची पाइपलाइन फुटली आहे.",
      preferredLanguage: "mr",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderSpeak("hi", {
      text: "सड़क की मरम्मत पूरी हो गई है।",
      preferredLanguage: "hi",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton disables playback without orange/red alert when browser has zero voices", () => {
  for (const [lang, text] of [
    ["en", "Official resolution text."],
    ["hi", "सड़क की मरम्मत पूरी हो गई है।"],
    ["mr", "पाण्याची पाइपलाइन फुटली आहे."],
  ] as const) {
    withSpeechEnv(lang, [], () => {
      const html = renderSpeak(lang, {
        text,
        preferredLanguage: lang,
        showVoiceSelector: true,
      });

      assert.match(html, /disabled=""/);
      assert.doesNotMatch(html, /<select/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
    });
  }
});
