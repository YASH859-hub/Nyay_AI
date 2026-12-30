import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import StateNotice from "../../components/citizen/StateNotice";
import AiClassificationCard from "../../components/citizen/submit/AiClassificationCard";
import ComplaintDescriptionSection from "../../components/citizen/submit/ComplaintDescriptionSection";
import EvidencePickerSection from "../../components/citizen/submit/EvidencePickerSection";
import LocationDetectionSection from "../../components/citizen/submit/LocationDetectionSection";
import ReviewConfirmScreen from "../../components/citizen/submit/ReviewConfirmScreen";
import SubmissionReceiptScreen from "../../components/citizen/submit/SubmissionReceiptScreen";
import { DESCRIPTION_MIN_LENGTH } from "../../components/citizen/submit/submitTypes";
import { useSubmitGrievanceState } from "../../components/citizen/submit/useSubmitGrievanceState";
import { useLanguage } from "../../i18n/LanguageContext";
import "../../citizen-submit.css";

export default function SubmitGrievance() {
  const { t } = useLanguage();
  const form = useSubmitGrievanceState();

  const steps = [
    { key: "form", num: 1, label: t("submitStepForm") },
    { key: "review", num: 2, label: t("submitStepReview") },
    { key: "receipt", num: 3, label: t("submitStepReceipt") },
  ] as const;

  const activeIndex = steps.findIndex((item) => item.key === form.step);
  const canAnalyze = form.state.description.trim().length >= DESCRIPTION_MIN_LENGTH;

  return (
    <CitizenPageShell active="submit">
      <Link to="/citizen/dashboard" className="citizen-page__back">
        <ArrowLeft size={16} aria-hidden="true" />
        {t("backToDashboard")}
      </Link>

      <section className="citizen-page__heading">
        <h1>{t("submitGrievance")}</h1>
        <p>{t("submitPageSubtitle")}</p>
      </section>

      <ol className="submit-stepper" aria-label={t("submitGrievance")}>
        {steps.map((item, index) => {
          const isActive = item.key === form.step;
          const isDone = index < activeIndex;
          return (
            <li
              key={item.key}
              className={`submit-step ${isActive ? "is-active" : ""} ${isDone ? "is-done" : ""}`.trim()}
              aria-current={isActive ? "step" : undefined}
            >
              <span className="submit-step__num" aria-hidden="true">
                {isDone ? <Check size={14} /> : item.num}
              </span>
              <span>{item.label}</span>
            </li>
          );
        })}
      </ol>

      {form.step === "form" && (
        <div className="submit-stack">
          <ComplaintDescriptionSection
            title={form.state.title}
            description={form.state.description}
            language={form.state.language}
            errors={form.errors}
            onTitleChange={form.setTitle}
            onDescriptionChange={form.setDescription}
            onClearText={form.clearText}
          />

          <AiClassificationCard
            aiDraft={form.state.aiDraft}
            categories={form.categories}
            canAnalyze={canAnalyze}
            analyzing={form.analyzing}
            error={form.aiError || form.errors.category}
            onAnalyze={() => void form.analyzeWithAi()}
            onSelectCategory={(id) => void form.selectCategory(id)}
            onApplySuggestedTitle={form.setTitle}
          />

          <EvidencePickerSection
            items={form.state.evidence}
            onAddFiles={form.addEvidenceFiles}
            onRemoveFile={form.removeEvidenceFile}
          />

          <LocationDetectionSection
            location={form.state.location}
            talukaOptions={form.talukaOptions}
            error={form.errors.location}
            onDetectGps={form.detectGpsLocation}
            onTalukaChange={form.setTalukaName}
            onDescriptionChange={form.setLocationDescription}
            onConfirmChange={form.setLocationConfirmed}
          />

          <div className="submit-footer-bar">
            <Link to="/citizen/dashboard" className="citizen-page__button secondary">
              <ArrowLeft size={16} aria-hidden="true" />
              {t("cancel")}
            </Link>
            <button
              type="button"
              className="citizen-page__button"
              onClick={form.continueToReview}
            >
              {t("submitContinueBtn")}
              <ArrowRight size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
      )}

      {form.step === "review" && (
        <div className="submit-stack">
          {form.submitError && (
            <StateNotice variant="error" message={form.submitError} />
          )}
          <ReviewConfirmScreen
            state={form.state}
            errors={form.errors}
            submitting={form.submitting}
            onConfirmChange={form.setFinalConfirmed}
            onEditBack={() => form.setStep("form")}
            onSubmit={() => void form.submitGrievance()}
          />
        </div>
      )}

      {form.step === "receipt" && (
        <SubmissionReceiptScreen state={form.state} onReset={form.resetAll} />
      )}
    </CitizenPageShell>
  );
}
