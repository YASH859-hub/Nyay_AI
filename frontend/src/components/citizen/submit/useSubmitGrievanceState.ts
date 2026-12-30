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
    candidate.length > 90
      ? `${candidate.slice(0, 87).replace(/\s+\S*$/, "").trim()}...`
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
  const [step, setStep] = useState<SubmitStep>("form");
  const [state, setState] = useState<SubmitFormState>(() =>
    createInitialState(language),
  );
  const [talukaOptions, setTalukaOptions] = useState<string[]>([]);
  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [analyzing, setAnalyzing] = useState(false);
  const [aiError, setAiError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [errors, setErrors] = useState<SubmitValidationErrors>({});
  const [submitting, setSubmitting] = useState(false);
  const [policyContext, setPolicyContext] = useState<{
    revision: string;
    answers: Record<string, unknown>;
  } | null>(null);
  const urlsRef = useRef<string[]>([]);

  useEffect(() => {
    const urls = urlsRef.current;
    return () => {
      urls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, []);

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

  async function analyzeWithAi(overrideText?: string): Promise<AnalyzeIntakeOutcome> {
    const rawText = (overrideText ?? state.description).trim();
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
        locale: language,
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

      setState((prev) => ({
        ...prev,
        description: rawText,
        title: prev.title.trim().length >= TITLE_MIN_LENGTH ? prev.title : fallbackTitle,
        location: {
          ...prev.location,
          talukaName: fallbackTaluka || prev.location.talukaName,
        },
      }));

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
    setState((prev) => ({ ...prev, language }));
    setStep("review");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function submitGrievance() {
    if (!state.confirmed) {
      setErrors((prev) => ({ ...prev, confirmation: t("submitValConfirmation") }));
      return;
    }
    if (!state.aiDraft?.categoryId) {
      setErrors((prev) => ({ ...prev, category: t("submitValCategory") }));
      return;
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
          original_language: language,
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

      setState((prev) => ({
        ...prev,
        receipt: {
          grievanceId: data.grievance_id,
          trackingNumber: data.tracking_number,
          status: data.status,
          slaDays: data.sla_days,
          slaDueAt: data.sla_due_at,
          uploadedEvidenceCount,
          failedEvidenceCount,
        },
      }));
      setStep("receipt");
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch {
      setSubmitError("We could not submit your grievance. Please check your details and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  function resetAll() {
    urlsRef.current.forEach((url) => URL.revokeObjectURL(url));
    urlsRef.current = [];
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
    state: { ...state, language },
    talukaOptions,
    categories,
    analyzing,
    aiError,
    submitError,
    errors,
    submitting,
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
