import { useEffect, useRef, useState } from "react";
import {
  citizenApi,
  type CategorySummary,
} from "../../../api/citizen";
import { useLanguage } from "../../../i18n/LanguageContext";
import {
  getCitizenPermissionsSnapshot,
  requestCitizenDevicePermissions,
  subscribeCitizenPermissions,
} from "../../../utils/citizenPermissions";
import {
  DESCRIPTION_MAX_LENGTH,
  DESCRIPTION_MIN_LENGTH,
  TITLE_MAX_LENGTH,
  TITLE_MIN_LENGTH,
  type SelectedEvidenceItem,
  type SubmitFormState,
  type SubmittedReceipt,
  type SubmitStep,
  type SubmitValidationErrors,
} from "./submitTypes";

export type AnalyzeIntakeOutcome = {
  ok: boolean;
  title?: string;
  categoryId?: string;
  categoryName?: string;
  subcategory?: string;
  departmentName?: string;
  talukaName?: string;
  locationDescription?: string;
  slaDays?: number;
  priority?: string;
  clarificationQuestions: string[];
  errorMessage?: string;
};

function deriveConciseTitle(rawText: string): string {
  const cleaned = rawText.replace(/\s+/g, " ").trim();
  if (!cleaned) return "";
  const firstClause = cleaned.split(/[.!?\n]/, 1)[0]?.trim() || cleaned;
  const candidate = firstClause.length >= TITLE_MIN_LENGTH ? firstClause : cleaned;
  const truncated =
    candidate.length > 180
      ? `${candidate.slice(0, 177).replace(/\s+\S*$/, "").trim()}...`
      : candidate;
  return truncated.charAt(0).toUpperCase() + truncated.slice(1);
}

function matchOfficialTaluka(
  candidate: string | null | undefined,
  talukaOptions: string[],
): string {
  const trimmed = candidate?.trim();
  if (!trimmed) return "";
  const lower = trimmed.toLowerCase();
  const exact = talukaOptions.find((t) => t.toLowerCase() === lower);
  if (exact) return exact;
  return trimmed;
}

function detectTalukaMentionFromText(
  rawText: string,
  talukaOptions: string[],
): string {
  const lower = rawText.toLowerCase();
  for (const taluka of talukaOptions) {
    const escaped = taluka.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const regex = new RegExp(`(^|[^a-z0-9])${escaped}([^a-z0-9]|$)`, "i");
    if (regex.test(lower)) {
      return taluka;
    }
  }
  return "";
}

const CATEGORY_KEYWORD_RULES: ReadonlyArray<{ id: string; terms: readonly string[]; weight?: number }> = [
  { id: "C017", weight: 5, terms: ["domestic violence", "harassment", "dowry", "women safety", "assault", "abuse", "घरगुती हिंसाचार", "घरेलू हिंसा", "छळ"] },
  { id: "C018", weight: 5, terms: ["child labour", "child abuse", "child marriage", "child safety", "बालमजुरी", "बाल सुरक्षा"] },
  { id: "C026", weight: 5, terms: ["bribe", "corruption", "kickback", "demanding money", "लाच", "भ्रष्टाचार", "रिश्वत"] },
  { id: "C003", weight: 4, terms: ["pipeline", "water leak", "pipe burst", "burst pipe", "water pipe", "leaking pipe", "pipe leakage", "shrinkage", "पाइपलाइन", "पाणी गळती", "पाईप फुटली", "पाइप लीक"] },
  { id: "C005", weight: 4, terms: ["contaminated water", "dirty water", "muddy water", "water quality", "foul smell water", "दूषित पाणी", "गंदा पानी"] },
  { id: "C004", weight: 3, terms: ["no water", "water supply", "drinking water", "water shortage", "irregular water", "low pressure", "पाणीपुरवठा", "पाणी नाही", "पीण्याचे पाणी", "पानी नहीं", "पानी की सप्लाई"] },
  { id: "C008", weight: 4, terms: ["blocked drain", "drainage", "gutter", "sewage", "manhole", "nalla", "clogged drain", "नाला", "गटार", "ड्रेनेज", "नाली बंद"] },
  { id: "C001", weight: 3, terms: ["pothole", "road damage", "broken road", "damaged road", "road repair", "road", "खड्डे", "रस्ता खराब", "सड़क", "गड्ढे"] },
  { id: "C002", weight: 4, terms: ["footpath", "sidewalk", "pavement", "पदमार्ग", "फुटपाथ"] },
  { id: "C007", weight: 4, terms: ["open dumping", "dumping ground", "illegal dumping", "कचरा ढीग"] },
  { id: "C006", weight: 3, terms: ["garbage", "waste collection", "trash", "rubbish", "dustbin", "कचरा", "कूड़ा"] },
  { id: "C009", weight: 4, terms: ["streetlight", "street light", "lamp post", "pole light", "पथदिवे", "स्ट्रीट लाइट"] },
  { id: "C010", weight: 3, terms: ["electricity", "power cut", "power outage", "transformer", "voltage", "electric wire", "वीज", "बिजली", "ट्रान्सफॉर्मर"] },
  { id: "C011", weight: 3, terms: ["hospital", "phc", "health centre", "clinic", "doctor", "medicine", "आरोग्य केंद्र", "रुग्णालय", "अस्पताल"] },
  { id: "C012", weight: 3, terms: ["public toilet", "sanitation hazard", "unsanitary", "स्वच्छतागृह", "शौचालय"] },
  { id: "C014", weight: 4, terms: ["7/12", "satbara", "land record", "mutation", "ferfar", "सातबारा", "फेरफार", "भूमि अभिलेख"] },
  { id: "C013", weight: 3, terms: ["certificate", "caste certificate", "income certificate", "domicile", "revenue", "दाखला", "प्रमाणपत्र"] },
  { id: "C015", weight: 3, terms: ["gram panchayat", "sarpanch", "gram sevak", "ग्रामपंचायत"] },
  { id: "C016", weight: 3, terms: ["park", "garden", "playground", "उद्यान", "बगीचा"] },
  { id: "C019", weight: 3, terms: ["pension", "welfare", "scholarship", "scheme", "अनुदान", "योजना", "पेन्शन"] },
  { id: "C020", weight: 3, terms: ["school", "teacher", "classroom", "education", "शाळा", "विद्यालय", "स्कूल"] },
  { id: "C021", weight: 3, terms: ["bus stop", "bus stand", "msrtc", "st bus", "transport", "बस स्थानक", "बस स्टॉप"] },
  { id: "C023", weight: 4, terms: ["irrigation", "canal", "सिंचन", "कालवा", "नहर"] },
  { id: "C022", weight: 3, terms: ["agriculture", "crop", "farmer", "fertilizer", "seeds", "शेती", "शेतकरी", "कृषी", "फसल"] },
  { id: "C024", weight: 4, terms: ["veterinary", "cattle", "livestock", "animal", "पशुवैद्यकीय", "जनावर"] },
  { id: "C025", weight: 4, terms: ["ration", "pds", "fair price shop", "रेशन", "राशन"] },
  { id: "C027", weight: 4, terms: ["flood", "waterlogging", "storm", "fallen tree", "disaster", "पूर", "वादळ", "बाढ़"] },
  { id: "C028", weight: 4, terms: ["wrong department", "wrongly routed", "misrouted", "चुकीचा विभाग"] },
  { id: "C029", weight: 3, terms: ["repeated", "unresolved", "multiple times", "reopened", "वारंवार", "बार-बार"] },
];

const LANDMARK_PREPOSITION_RE =
  /\b(?:near|beside|opposite|behind|outside|in front of|next to|close to|at)\s+(?:the\s+)?(?:bus stop|bus stand|school|hospital|clinic|park|garden|market|station|railway station|temple|chowk)\b/gi;

function inferCategoryIdFromText(
  rawText: string,
  categories: CategorySummary[],
  aiCategoryNameHint?: string,
): string {
  if (categories.length === 0) return "";
  const validIds = new Set(categories.map((c) => c.category_id));

  if (aiCategoryNameHint?.trim()) {
    const hint = aiCategoryNameHint.trim().toLowerCase();
    const direct = categories.find(
      (c) =>
        c.category_id.toLowerCase() === hint ||
        c.category.toLowerCase() === hint ||
        c.subcategory.toLowerCase() === hint ||
        `${c.category} ${c.subcategory}`.toLowerCase().includes(hint),
    );
    if (direct) return direct.category_id;
  }

  // Strip landmark phrases like "near the bus stop" or "opposite school" so location
  // landmarks never override the actual defect (e.g. streetlights / pipeline / pothole).
  const lowerFull = rawText.toLowerCase();
  const lowerProblem = lowerFull.replace(LANDMARK_PREPOSITION_RE, " ");
  let bestId = "";
  let bestScore = 0;

  for (const rule of CATEGORY_KEYWORD_RULES) {
    if (!validIds.has(rule.id)) continue;
    let score = 0;
    const baseWeight = rule.weight ?? 2;
    for (const term of rule.terms) {
      if (lowerProblem.includes(term)) {
        score += term.includes(" ") ? baseWeight * 2 : baseWeight;
      } else if (lowerFull.includes(term)) {
        // Landmark-only mention gets minimal fallback weight so it never beats a real defect.
        score += 1;
      }
    }
    if (score > bestScore) {
      bestScore = score;
      bestId = rule.id;
    }
  }
  if (bestId) return bestId;

  const tokens = lowerProblem.split(/[^\p{L}\p{M}0-9]+/u).filter((w) => w.length >= 4);
  for (const cat of categories) {
    const hay = `${cat.category} ${cat.subcategory}`.toLowerCase();
    let score = 0;
    for (const tok of tokens) {
      if (hay.includes(tok)) score += 1;
    }
    if (score > bestScore) {
      bestScore = score;
      bestId = cat.category_id;
    }
  }
  return bestScore > 0 ? bestId : "";
}

const DRAFT_STORAGE_KEY = "nyay_saathi_citizen_grievance_draft_v1";

type PersistedDraftPayload = {
  title: string;
  description: string;
  language?: "en" | "hi" | "mr" | null;
  aiDraft: SubmitFormState["aiDraft"];
  location: SubmitFormState["location"];
  confirmed: boolean;
  idempotencyKey: string;
  step: SubmitStep;
  pendingOfflineSubmit: boolean;
  policyContext: { revision: string; answers: Record<string, unknown> } | null;
};

function loadPersistedDraft(): PersistedDraftPayload | null {
  try {
    const raw = window.localStorage.getItem(DRAFT_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedDraftPayload>;
    if (!parsed || (!parsed.title?.trim() && !parsed.description?.trim())) {
      return null;
    }
    const restoredLang =
      parsed.language === "en" || parsed.language === "hi" || parsed.language === "mr"
        ? parsed.language
        : null;
    return {
      title: parsed.title ?? "",
      description: parsed.description ?? "",
      language: restoredLang,
      aiDraft: parsed.aiDraft ?? null,
      location: parsed.location ?? {
        status: "idle",
        district: "Nanded",
        talukaName: "",
        locality: "",
        locationDescription: "",
        confirmed: false,
        isPreviewOnly: false,
      },
      confirmed: Boolean(parsed.confirmed),
      idempotencyKey: parsed.idempotencyKey || crypto.randomUUID(),
      step: parsed.step === "review" ? "review" : "form",
      pendingOfflineSubmit: Boolean(parsed.pendingOfflineSubmit),
      policyContext: parsed.policyContext ?? null,
    };
  } catch {
    return null;
  }
}

function clearPersistedDraft(): void {
  try {
    window.localStorage.removeItem(DRAFT_STORAGE_KEY);
  } catch {
    // Ignore storage quota / private mode failures
  }
}

function createInitialState(language: "en" | "hi" | "mr"): SubmitFormState {
  const cached = getCitizenPermissionsSnapshot().cachedLocation;
  return {
    title: "",
    description: "",
    language,
    aiDraft: null,
    evidence: [],
    location: {
      status: cached?.talukaName ? "resolved" : "idle",
      district: cached?.district || "Nanded",
      talukaName: cached?.talukaName || "",
      locality: cached?.locality || "",
      locationDescription: cached?.locality || "",
      confirmed: false,
      isPreviewOnly: false,
      message: cached?.talukaName
        ? `Auto-detected Nanded taluka: ${cached.talukaName}. Please review and confirm.`
        : undefined,
    },
    confirmed: false,
    idempotencyKey: crypto.randomUUID(),
    receipt: null,
  };
}

export function useSubmitGrievanceState() {
  const { language, t } = useLanguage();
  const [restoredDraft] = useState<PersistedDraftPayload | null>(() =>
    typeof window !== "undefined" ? loadPersistedDraft() : null,
  );

  const [languageOverride, setLanguageOverride] = useState<"en" | "hi" | "mr" | null>(
    () => restoredDraft?.language ?? null,
  );
  const effectiveLanguage = languageOverride ?? language;
  const [step, setStep] = useState<SubmitStep>(() => restoredDraft?.step ?? "form");
  const [state, setState] = useState<SubmitFormState>(() => {
    const base = createInitialState(restoredDraft?.language ?? language);
    if (!restoredDraft) return base;
    return {
      ...base,
      title: restoredDraft.title,
      description: restoredDraft.description,
      aiDraft: restoredDraft.aiDraft,
      location: restoredDraft.location,
      confirmed: restoredDraft.confirmed,
      idempotencyKey: restoredDraft.idempotencyKey,
    };
  });
  const [talukaOptions, setTalukaOptions] = useState<string[]>([]);
  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [analyzing, setAnalyzing] = useState(false);
  const [aiError, setAiError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [errors, setErrors] = useState<SubmitValidationErrors>({});
  const [submitting, setSubmitting] = useState(false);
  const [isOnline, setIsOnline] = useState<boolean>(() =>
    typeof navigator !== "undefined" ? navigator.onLine : true,
  );
  const [pendingOfflineSubmit, setPendingOfflineSubmit] = useState<boolean>(
    () => Boolean(restoredDraft?.pendingOfflineSubmit),
  );
  const [draftRestored, setDraftRestored] = useState<boolean>(() => Boolean(restoredDraft));
  const [policyContext, setPolicyContext] = useState<{
    revision: string;
    answers: Record<string, unknown>;
  } | null>(() => restoredDraft?.policyContext ?? null);
  const urlsRef = useRef<string[]>([]);
  const submitGrievanceRef = useRef<() => Promise<SubmittedReceipt | null>>(async () => null);

  useEffect(() => {
    const urls = urlsRef.current;
    return () => {
      urls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, []);

  // E05: Persist unfinished grievance draft + locked idempotencyKey + detected language automatically.
  useEffect(() => {
    if (step === "receipt" || state.receipt) {
      clearPersistedDraft();
      return;
    }
    if (!state.title.trim() && !state.description.trim()) {
      clearPersistedDraft();
      return;
    }
    try {
      const payload: PersistedDraftPayload = {
        title: state.title,
        description: state.description,
        language: languageOverride,
        aiDraft: state.aiDraft,
        location: state.location,
        confirmed: state.confirmed,
        idempotencyKey: state.idempotencyKey,
        step,
        pendingOfflineSubmit,
        policyContext,
      };
      window.localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // Ignore storage failures
    }
  }, [
    step,
    state.receipt,
    state.title,
    state.description,
    languageOverride,
    state.aiDraft,
    state.location,
    state.confirmed,
    state.idempotencyKey,
    pendingOfflineSubmit,
    policyContext,
  ]);

  // E05: Monitor online/offline state and auto-retry queued submission on reconnect.
  useEffect(() => {
    const handleOffline = () => setIsOnline(false);
    const handleOnline = () => {
      setIsOnline(true);
    };
    window.addEventListener("offline", handleOffline);
    window.addEventListener("online", handleOnline);
    return () => {
      window.removeEventListener("offline", handleOffline);
      window.removeEventListener("online", handleOnline);
    };
  }, []);

  useEffect(() => {
    if (isOnline && pendingOfflineSubmit && !submitting && !state.receipt) {
      void submitGrievanceRef.current();
    }
  }, [isOnline, pendingOfflineSubmit, submitting, state.receipt]);

  useEffect(() => {
    let active = true;
    Promise.all([citizenApi.getTalukas(), citizenApi.getCategories()])
      .then(([talukasRes, categoriesRes]) => {
        if (!active) return;
        setTalukaOptions(talukasRes.data.items.map((item) => item.name));
        setCategories(categoriesRes.data.items);
      })
      .catch(() => {
        if (!active) return;
        setTalukaOptions([]);
        setCategories([]);
      });
    return () => {
      active = false;
    };
  }, []);

  function setTitle(title: string) {
    setState((prev) => ({ ...prev, title }));
    setErrors((prev) => ({ ...prev, title: undefined }));
  }

  function setDescription(description: string) {
    setState((prev) => ({ ...prev, description }));
    setErrors((prev) => ({ ...prev, description: undefined }));
  }

  function clearText() {
    setState((prev) => ({ ...prev, title: "", description: "" }));
    setErrors((prev) => ({ ...prev, title: undefined, description: undefined }));
    setAiError("");
  }

  useEffect(() => {
    const unsubscribe = subscribeCitizenPermissions((snapshot) => {
      const cached = snapshot.cachedLocation;
      if (!cached?.talukaName) return;
      setState((prev) => {
        if (prev.location.talukaName) return prev;
        return {
          ...prev,
          location: {
            ...prev.location,
            status: "resolved",
            district: cached.district || prev.location.district,
            talukaName: cached.talukaName,
            locality: cached.locality || prev.location.locality,
            locationDescription:
              prev.location.locationDescription || cached.locality || "",
            confirmed: false,
            isPreviewOnly: false,
            message: `Auto-detected Nanded taluka: ${cached.talukaName}. Please review and confirm.`,
          },
        };
      });
    });
    return unsubscribe;
  }, []);

  async function analyzeWithAi(
    overrideText?: string,
    overrideLocale?: "en" | "hi" | "mr",
  ): Promise<AnalyzeIntakeOutcome> {
    const rawText = (overrideText ?? state.description).trim();
    const requestLocale = overrideLocale ?? effectiveLanguage;
    if (rawText.length < 5) {
      const msg = t("submitValDesc");
      setAiError(msg);
      return { ok: false, clarificationQuestions: [], errorMessage: msg };
    }

    setAnalyzing(true);
    setAiError("");

    const permissionsSnapshot = getCitizenPermissionsSnapshot();
    const cachedDeviceTaluka = permissionsSnapshot.cachedLocation?.talukaName || undefined;
    const explicitTalukaHint =
      state.location.status === "manual" && state.location.talukaName
        ? state.location.talukaName
        : undefined;

    try {
      const response = await citizenApi.analyzeIntake({
        raw_text: rawText,
        locale: requestLocale,
        title: state.title.trim().length >= TITLE_MIN_LENGTH ? state.title.trim() : undefined,
        taluka_hint: explicitTalukaHint,
        suggested_device_taluka: cachedDeviceTaluka,
        location_description: state.location.locationDescription.trim() || undefined,
      });
      const data = response.data as {
        thread_id?: string;
        draft?: {
          title?: string | null;
          category_id?: string | null;
          category_name?: string | null;
          taluka_name?: string | null;
          location_description_redacted?: string | null;
          department_id?: string | null;
          department_name?: string | null;
          priority?: string | null;
          sla_days?: number | null;
          clarification_questions?: string[];
        } | null;
        clarification?: {
          clarification_questions?: string[];
          draft_preview?: {
            title?: string | null;
            category_id?: string | null;
            category_name?: string | null;
            taluka_name?: string | null;
            location_description_redacted?: string | null;
            department_id?: string | null;
            department_name?: string | null;
            priority?: string | null;
            sla_days?: number | null;
          };
        } | null;
      };

      const draft = data.draft ?? data.clarification?.draft_preview ?? null;
      const clarificationQuestions = [
        ...(data.draft?.clarification_questions ?? []),
        ...(data.clarification?.clarification_questions ?? []),
      ].filter((q, idx, arr) => Boolean(q?.trim()) && arr.indexOf(q) === idx);

      const resolvedTitle =
        (draft?.title && draft.title.trim().length >= TITLE_MIN_LENGTH
          ? draft.title.trim()
          : "") ||
        state.title.trim() ||
        deriveConciseTitle(rawText);

      const resolvedTaluka =
        matchOfficialTaluka(draft?.taluka_name, talukaOptions) ||
        state.location.talukaName ||
        cachedDeviceTaluka ||
        detectTalukaMentionFromText(rawText, talukaOptions);

      const resolvedLocationDesc =
        draft?.location_description_redacted?.trim() ||
        state.location.locationDescription.trim() ||
        permissionsSnapshot.cachedLocation?.locality ||
        "";

      let resolvedCategoryId = draft?.category_id || "";
      let resolvedCategoryName = draft?.category_name || "";
      let resolvedSubcategory = "";
      let resolvedDepartmentId = draft?.department_id || "";
      let resolvedDepartmentName = draft?.department_name || "";
      let resolvedSlaDays = draft?.sla_days ?? undefined;

      if (!resolvedCategoryId || !categories.some((c) => c.category_id === resolvedCategoryId)) {
        const inferredId = inferCategoryIdFromText(
          rawText,
          categories,
          resolvedCategoryId || resolvedCategoryName || undefined,
        );
        if (inferredId) {
          resolvedCategoryId = inferredId;
        }
      }

      if (resolvedCategoryId) {
        const matched = categories.find((c) => c.category_id === resolvedCategoryId);
        if (matched) {
          resolvedCategoryName = resolvedCategoryName || matched.category;
          resolvedSubcategory = matched.subcategory;
        }
        if (!resolvedDepartmentName || !resolvedSubcategory) {
          try {
            const detailRes = await citizenApi.getCategory(resolvedCategoryId);
            const detail = detailRes.data;
            resolvedCategoryId = detail.category_id;
            resolvedCategoryName = resolvedCategoryName || detail.category;
            resolvedSubcategory = resolvedSubcategory || detail.subcategory;
            resolvedDepartmentId = resolvedDepartmentId || detail.responsible_department_id;
            resolvedDepartmentName = resolvedDepartmentName || detail.responsible_department;
            resolvedSlaDays = resolvedSlaDays ?? detail.sla_days;
          } catch {
            // Keep AI draft values when category detail fetch fails.
          }
        }
      }

      setState((prev) => ({
        ...prev,
        description: rawText,
        title: prev.title.trim().length >= TITLE_MIN_LENGTH ? prev.title : resolvedTitle,
        aiDraft: resolvedCategoryId
          ? {
              threadId: data.thread_id,
              suggestedTitle: resolvedTitle || undefined,
              categoryId: resolvedCategoryId,
              category: resolvedCategoryName || resolvedCategoryId,
              subcategory: resolvedSubcategory || t("notAvailable"),
              departmentId: resolvedDepartmentId,
              departmentName: resolvedDepartmentName || t("notAvailable"),
              slaDays: resolvedSlaDays,
              clarificationHint: clarificationQuestions.join(" ") || undefined,
            }
          : prev.aiDraft,
        location: {
          ...prev.location,
          talukaName: resolvedTaluka || prev.location.talukaName,
          locationDescription:
            resolvedLocationDesc || prev.location.locationDescription,
          status:
            resolvedTaluka && prev.location.status === "idle"
              ? "resolved"
              : prev.location.status,
          message:
            resolvedTaluka && !prev.location.message
              ? `Suggested Nanded taluka: ${resolvedTaluka}. Please review and confirm.`
              : prev.location.message,
        },
      }));

      if (!resolvedCategoryId) {
        const nonTitleHint = clarificationQuestions.find(
          (q) => !q.toLowerCase().includes("title"),
        );
        const msg =
          nonTitleHint ||
          "Could not automatically classify a category from that message. Please select the matching category below.";
        setAiError(msg);
        return {
          ok: true,
          title: resolvedTitle,
          talukaName: resolvedTaluka || undefined,
          locationDescription: resolvedLocationDesc || undefined,
          clarificationQuestions,
          errorMessage: msg,
        };
      }

      setErrors((prev) => ({
        ...prev,
        title: undefined,
        category: undefined,
      }));
      return {
        ok: true,
        title: resolvedTitle,
        categoryId: resolvedCategoryId,
        categoryName: resolvedCategoryName || resolvedCategoryId,
        subcategory: resolvedSubcategory || undefined,
        departmentName: resolvedDepartmentName || undefined,
        talukaName: resolvedTaluka || undefined,
        locationDescription: resolvedLocationDesc || undefined,
        slaDays: resolvedSlaDays,
        priority: draft?.priority || undefined,
        clarificationQuestions,
      };
    } catch {
      const fallbackTitle = state.title.trim() || deriveConciseTitle(rawText);
      const fallbackTaluka =
        state.location.talukaName ||
        cachedDeviceTaluka ||
        detectTalukaMentionFromText(rawText, talukaOptions);
      const fallbackCategoryId = inferCategoryIdFromText(rawText, categories);

      let fbCategoryName = "";
      let fbSubcategory = "";
      let fbDeptId = "";
      let fbDeptName = "";
      let fbSlaDays: number | undefined;

      if (fallbackCategoryId) {
        const matched = categories.find((c) => c.category_id === fallbackCategoryId);
        if (matched) {
          fbCategoryName = matched.category;
          fbSubcategory = matched.subcategory;
        }
        try {
          const detailRes = await citizenApi.getCategory(fallbackCategoryId);
          fbCategoryName = detailRes.data.category;
          fbSubcategory = detailRes.data.subcategory;
          fbDeptId = detailRes.data.responsible_department_id;
          fbDeptName = detailRes.data.responsible_department;
          fbSlaDays = detailRes.data.sla_days;
        } catch {
          // Keep matched catalog summary if detail fetch fails.
        }
      }

      setState((prev) => ({
        ...prev,
        description: rawText,
        title: prev.title.trim().length >= TITLE_MIN_LENGTH ? prev.title : fallbackTitle,
        aiDraft: fallbackCategoryId
          ? {
              suggestedTitle: fallbackTitle || undefined,
              categoryId: fallbackCategoryId,
              category: fbCategoryName || fallbackCategoryId,
              subcategory: fbSubcategory || t("notAvailable"),
              departmentId: fbDeptId,
              departmentName: fbDeptName || t("notAvailable"),
              slaDays: fbSlaDays,
            }
          : prev.aiDraft,
        location: {
          ...prev.location,
          talukaName: fallbackTaluka || prev.location.talukaName,
          status:
            fallbackTaluka && prev.location.status === "idle"
              ? "resolved"
              : prev.location.status,
          message:
            fallbackTaluka && !prev.location.message
              ? `Suggested Nanded taluka: ${fallbackTaluka}. Please review and confirm.`
              : prev.location.message,
        },
      }));

      if (fallbackCategoryId) {
        setErrors((prev) => ({
          ...prev,
          title: undefined,
          category: undefined,
        }));
        return {
          ok: true,
          title: fallbackTitle,
          categoryId: fallbackCategoryId,
          categoryName: fbCategoryName || fallbackCategoryId,
          subcategory: fbSubcategory || undefined,
          departmentName: fbDeptName || undefined,
          talukaName: fallbackTaluka || undefined,
          slaDays: fbSlaDays,
          clarificationQuestions: [],
        };
      }

      const msg =
        "Live AI intake is currently unavailable. Please review and pick a category below.";
      setAiError(msg);
      return {
        ok: false,
        title: fallbackTitle,
        talukaName: fallbackTaluka || undefined,
        clarificationQuestions: [],
        errorMessage: msg,
      };
    } finally {
      setAnalyzing(false);
    }
  }

  async function selectCategory(categoryId: string) {
    if (!categoryId) {
      setState((prev) => ({ ...prev, aiDraft: null }));
      return;
    }
    const summary = categories.find((item) => item.category_id === categoryId);
    setAiError("");
    try {
      const detailRes = await citizenApi.getCategory(categoryId);
      const detail = detailRes.data;
      setState((prev) => ({
        ...prev,
        aiDraft: {
          categoryId: detail.category_id,
          category: detail.category,
          subcategory: detail.subcategory,
          departmentId: detail.responsible_department_id,
          departmentName: detail.responsible_department,
          slaDays: detail.sla_days,
        },
      }));
      setErrors((prev) => ({ ...prev, category: undefined }));
    } catch {
      if (summary) {
        setState((prev) => ({
          ...prev,
          aiDraft: {
            categoryId: summary.category_id,
            category: summary.category,
            subcategory: summary.subcategory,
            departmentId: "",
            departmentName: t("notAvailable"),
          },
        }));
        setErrors((prev) => ({ ...prev, category: undefined }));
      }
    }
  }

  function addEvidenceFiles(files: File[]) {
    const added: SelectedEvidenceItem[] = files.map((file) => {
      const previewUrl = URL.createObjectURL(file);
      urlsRef.current.push(previewUrl);
      return {
        id: crypto.randomUUID(),
        file,
        previewUrl,
        name: file.name,
        sizeBytes: file.size,
        mimeType: file.type,
      };
    });
    setState((prev) => ({ ...prev, evidence: [...prev.evidence, ...added] }));
  }

  function removeEvidenceFile(id: string) {
    setState((prev) => {
      const target = prev.evidence.find((item) => item.id === id);
      if (target) {
        URL.revokeObjectURL(target.previewUrl);
        urlsRef.current = urlsRef.current.filter((u) => u !== target.previewUrl);
      }
      return {
        ...prev,
        evidence: prev.evidence.filter((item) => item.id !== id),
      };
    });
  }

  function detectGpsLocation() {
    if (!navigator.geolocation) {
      setState((prev) => ({
        ...prev,
        location: { ...prev.location, status: "unavailable", isPreviewOnly: false },
      }));
      return;
    }

    setState((prev) => ({
      ...prev,
      location: { ...prev.location, status: "locating", message: undefined },
    }));

    void requestCitizenDevicePermissions(language, { force: true }).then((snapshot) => {
      if (snapshot.cachedLocation?.talukaName) {
        setState((prev) => ({
          ...prev,
          location: {
            ...prev.location,
            status: "resolved",
            district: snapshot.cachedLocation!.district || "Nanded",
            talukaName: snapshot.cachedLocation!.talukaName,
            locality: snapshot.cachedLocation!.locality || "",
            locationDescription:
              prev.location.locationDescription ||
              snapshot.cachedLocation!.locality ||
              "",
            confirmed: false,
            isPreviewOnly: false,
            message: `Detected Nanded taluka: ${snapshot.cachedLocation!.talukaName}. Please confirm below.`,
          },
        }));
        setErrors((prev) => ({ ...prev, location: undefined }));
        return;
      }

      setState((prev) => ({
        ...prev,
        location: {
          ...prev.location,
          status:
            snapshot.locationStatus === "denied"
              ? "permission_denied"
              : "unavailable",
          isPreviewOnly: false,
          message: snapshot.locationMessage,
        },
      }));
    });
  }

  function setTalukaName(talukaName: string) {
    setState((prev) => ({
      ...prev,
      location: {
        ...prev.location,
        talukaName,
        confirmed: false,
        status: talukaName ? "manual" : "idle",
      },
    }));
    setErrors((prev) => ({ ...prev, location: undefined }));
  }

  function setLocationDescription(locationDescription: string) {
    setState((prev) => ({
      ...prev,
      location: { ...prev.location, locationDescription },
    }));
  }

  function setLocationConfirmed(confirmed: boolean) {
    setState((prev) => ({
      ...prev,
      location: { ...prev.location, confirmed },
    }));
    setErrors((prev) => ({ ...prev, location: undefined }));
  }

  function setFinalConfirmed(confirmed: boolean) {
    setState((prev) => ({ ...prev, confirmed }));
    setErrors((prev) => ({ ...prev, confirmation: undefined }));
  }

  function validateForm(): boolean {
    const nextErrors: SubmitValidationErrors = {};
    const titleLen = state.title.trim().length;
    const descLen = state.description.trim().length;

    if (titleLen < TITLE_MIN_LENGTH || titleLen > TITLE_MAX_LENGTH) {
      nextErrors.title = t("submitValTitle");
    }
    if (descLen < DESCRIPTION_MIN_LENGTH || descLen > DESCRIPTION_MAX_LENGTH) {
      nextErrors.description = t("submitValDesc");
    }
    if (!state.aiDraft?.categoryId) {
      nextErrors.category = t("submitValCategory");
    }
    if (!state.location.talukaName || !state.location.confirmed) {
      nextErrors.location = t("submitValLocation");
    }

    setErrors(nextErrors);
    return Object.keys(nextErrors).length === 0;
  }

  function continueToReview() {
    if (!validateForm()) return;
    setSubmitError("");
    setState((prev) => ({ ...prev, language: effectiveLanguage }));
    setStep("review");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function submitGrievance(
    overrideLanguage?: "en" | "hi" | "mr",
  ): Promise<SubmittedReceipt | null> {
    if (!state.confirmed) {
      setErrors((prev) => ({ ...prev, confirmation: t("submitValConfirmation") }));
      return null;
    }
    if (!state.aiDraft?.categoryId) {
      setErrors((prev) => ({ ...prev, category: t("submitValCategory") }));
      return null;
    }

    const submitLanguage = overrideLanguage ?? effectiveLanguage;
    if (typeof navigator !== "undefined" && !navigator.onLine) {
      setIsOnline(false);
      setPendingOfflineSubmit(true);
      setSubmitError(
        "No internet connection — your grievance is saved pending and will automatically submit once you reconnect (producing only one tracking number).",
      );
      return null;
    }

    setSubmitting(true);
    setSubmitError("");
    try {
      const response = await citizenApi.submitGrievance(
        {
          title: state.title.trim(),
          description: state.description.trim(),
          category_id: state.aiDraft.categoryId,
          taluka_name: state.location.talukaName,
          original_language: submitLanguage,
          location_description: state.location.locationDescription.trim() || null,
          ...(policyContext ? {
            policy_revision: policyContext.revision,
            answers: policyContext.answers,
          } : {}),
        },
        state.idempotencyKey,
      );
      const data = response.data as {
        grievance_id: string;
        tracking_number: string;
        status: string;
        department_name?: string;
        original_language?: "en" | "hi" | "mr";
        is_sensitive?: boolean;
        identity_hiding?: boolean;
        sla_days?: number;
        sla_due_at?: string;
      };
      let uploadedEvidenceCount = 0;
      let failedEvidenceCount = 0;
      for (const item of state.evidence) {
        try {
          await citizenApi.uploadAttachment(
            data.grievance_id,
            item.file,
            crypto.randomUUID(),
            { evidence_type: "CITIZEN_INITIAL" },
          );
          uploadedEvidenceCount += 1;
        } catch {
          failedEvidenceCount += 1;
        }
      }

      setPendingOfflineSubmit(false);
      setDraftRestored(false);
      clearPersistedDraft();
      const receipt: SubmittedReceipt = {
        grievanceId: data.grievance_id,
        trackingNumber: data.tracking_number,
        status: data.status,
        departmentName: data.department_name ?? (state.aiDraft?.departmentName || undefined),
        originalLanguage: data.original_language ?? submitLanguage,
        isSensitive: Boolean(data.is_sensitive || data.identity_hiding),
        slaDays: data.sla_days ?? state.aiDraft?.slaDays,
        slaDueAt: data.sla_due_at,
        uploadedEvidenceCount,
        failedEvidenceCount,
      };
      setState((prev) => ({
        ...prev,
        language: receipt.originalLanguage ?? submitLanguage,
        receipt,
      }));
      setStep("receipt");
      window.scrollTo({ top: 0, behavior: "smooth" });
      return receipt;
    } catch (err) {
      const hasHttpResponse = Boolean(
        (err as { response?: { status?: number } })?.response?.status,
      );
      if (!hasHttpResponse || (typeof navigator !== "undefined" && !navigator.onLine)) {
        setPendingOfflineSubmit(true);
        setSubmitError(
          "Connection dropped during submission — your grievance is saved pending with the same submission key and will automatically retry when your device reconnects.",
        );
      } else {
        setPendingOfflineSubmit(false);
        setSubmitError("We could not submit your grievance. Please check your details and try again.");
      }
      return null;
    } finally {
      setSubmitting(false);
    }
  }

  useEffect(() => {
    submitGrievanceRef.current = () => submitGrievance();
  });

  function resetAll() {
    urlsRef.current.forEach((url) => URL.revokeObjectURL(url));
    urlsRef.current = [];
    clearPersistedDraft();
    setPendingOfflineSubmit(false);
    setDraftRestored(false);
    setLanguageOverride(null);
    setState(createInitialState(language));
    setPolicyContext(null);
    setErrors({});
    setAiError("");
    setSubmitError("");
    setStep("form");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  return {
    step,
    setStep,
    setPolicyContext: (revision: string, answers: Record<string, unknown>) =>
      setPolicyContext({ revision, answers }),
    setOriginalLanguage: (nextLang: "en" | "hi" | "mr" | null) => {
      setLanguageOverride(nextLang);
      if (nextLang) {
        setState((prev) => ({ ...prev, language: nextLang }));
      }
    },
    state: { ...state, language: effectiveLanguage },
    talukaOptions,
    categories,
    analyzing,
    aiError,
    submitError,
    errors,
    submitting,
    isOnline,
    pendingOfflineSubmit,
    draftRestored,
    dismissDraftRestored: () => setDraftRestored(false),
    setTitle,
    setDescription,
    clearText,
    analyzeWithAi,
    selectCategory,
    addEvidenceFiles,
    removeEvidenceFile,
    detectGpsLocation,
    setTalukaName,
    setLocationDescription,
    setLocationConfirmed,
    setFinalConfirmed,
    continueToReview,
    submitGrievance,
    resetAll,
  };
}
