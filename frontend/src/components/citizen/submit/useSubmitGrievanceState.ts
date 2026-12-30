import { useEffect, useRef, useState } from "react";
import {
  citizenApi,
  type CategorySummary,
} from "../../../api/citizen";
import { useLanguage } from "../../../i18n/LanguageContext";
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

function createInitialState(language: "en" | "hi" | "mr"): SubmitFormState {
  return {
    title: "",
    description: "",
    language,
    aiDraft: null,
    evidence: [],
    location: {
      status: "idle",
      district: "Nanded",
      talukaName: "",
      locality: "",
      locationDescription: "",
      confirmed: false,
      isPreviewOnly: false,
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

  async function analyzeWithAi() {
    setAnalyzing(true);
    setAiError("");
    try {
      const response = await citizenApi.analyzeIntake({
        raw_text: state.description.trim(),
        locale: language,
        title: state.title.trim() || undefined,
        taluka_hint: state.location.talukaName || undefined,
        location_description: state.location.locationDescription.trim() || undefined,
      });
      const data = response.data as {
        thread_id?: string;
        draft?: {
          title?: string | null;
          category_id?: string | null;
          category_name?: string | null;
          department_id?: string | null;
          department_name?: string | null;
          sla_days?: number | null;
          clarification_questions?: string[];
        } | null;
      };
      const draft = data.draft;
      if (!draft?.category_id) {
        setAiError(
          draft?.clarification_questions?.[0] ||
            t("submitValCategory"),
        );
        return;
      }

      const matched = categories.find((c) => c.category_id === draft.category_id);
      setState((prev) => ({
        ...prev,
        aiDraft: {
          threadId: data.thread_id,
          suggestedTitle: draft.title || undefined,
          categoryId: draft.category_id!,
          category: draft.category_name || matched?.category || draft.category_id!,
          subcategory: matched?.subcategory || t("notAvailable"),
          departmentId: draft.department_id || "",
          departmentName: draft.department_name || t("notAvailable"),
          slaDays: draft.sla_days ?? undefined,
          clarificationHint: draft.clarification_questions?.join(" ") || undefined,
        },
      }));
      setErrors((prev) => ({ ...prev, category: undefined }));
    } catch {
      setAiError("Live AI intake is currently unavailable. Please select a real category below.");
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

    navigator.geolocation.getCurrentPosition(
      (position) => {
        void citizenApi
          .resolveLocation({
            latitude: position.coords.latitude,
            longitude: position.coords.longitude,
            accuracy_meters:
              Number.isFinite(position.coords.accuracy) && position.coords.accuracy > 0
                ? position.coords.accuracy
                : null,
            locale: language,
            purpose: "grievance_intake",
          })
          .then((response) => {
            const res = response.data;
            if (res.taluka_valid && res.location.taluka_name) {
              setState((prev) => ({
                ...prev,
                location: {
                  ...prev.location,
                  status: "resolved",
                  talukaName: res.location.taluka_name || "",
                  locality: res.location.locality || "",
                  confirmed: false,
                  isPreviewOnly: false,
                  message: `Detected Nanded taluka: ${res.location.taluka_name}. Please confirm below.`,
                },
              }));
              setErrors((prev) => ({ ...prev, location: undefined }));
              return;
            }
            setState((prev) => ({
              ...prev,
              location: {
                ...prev.location,
                status: "unavailable",
                isPreviewOnly: false,
                message:
                  res.resolution_status === "OUTSIDE_SERVICE_AREA"
                    ? "Detected location is outside Nanded District service area. Please choose a valid Nanded taluka manually."
                    : res.resolution_status === "LOW_ACCURACY"
                      ? "GPS accuracy is too low to confirm your taluka. Please retry or select manually."
                      : "Could not match a unique Nanded taluka automatically. Please select manually.",
              },
            }));
          })
          .catch(() => {
            setState((prev) => ({
              ...prev,
              location: {
                ...prev.location,
                status: "unavailable",
                isPreviewOnly: false,
                message:
                  "Location resolution service is currently unavailable. Please select your Nanded taluka manually.",
              },
            }));
          });
      },
      (geoError) => {
        setState((prev) => ({
          ...prev,
          location: {
            ...prev.location,
            status:
              geoError.code === geoError.PERMISSION_DENIED
                ? "permission_denied"
                : "unavailable",
            isPreviewOnly: false,
            message: undefined,
          },
        }));
      },
      { enableHighAccuracy: true, timeout: 10_000, maximumAge: 0 },
    );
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
