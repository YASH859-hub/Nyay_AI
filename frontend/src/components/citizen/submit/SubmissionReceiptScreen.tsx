import { ArrowRight, CheckCircle2, FolderOpen, LayoutDashboard, RotateCcw } from "lucide-react";
import { Link } from "react-router-dom";
import { useLanguage } from "../../../i18n/LanguageContext";
import { getLocalizedCategoryLabel } from "../../../i18n/masterLabels";
import type { SubmitFormState } from "./submitTypes";

type SubmissionReceiptScreenProps = {
  state: SubmitFormState;
  onReset: () => void;
};

export default function SubmissionReceiptScreen({
  state,
  onReset,
}: SubmissionReceiptScreenProps) {
  const { language, t } = useLanguage();
  const receipt = state.receipt;
  const localizedDraft = state.aiDraft
    ? getLocalizedCategoryLabel(
        state.aiDraft.categoryId,
        state.aiDraft.category,
        state.aiDraft.subcategory,
        language,
      )
    : null;

  return (
    <section className="submit-section submit-receipt-card">
      <div className="submit-receipt-hero">
        <span className="submit-receipt-icon" aria-hidden="true">
          <CheckCircle2 size={24} />
        </span>
        <div>
          <h2 className="submit-section__title">{t("statusSubmitted")}</h2>
          <p className="submit-section__subtitle" style={{ marginTop: 6 }}>
            {receipt?.trackingNumber ? (
              <span className="citizen-mono">{receipt.trackingNumber}</span>
            ) : (
              t("notAvailable")
            )}
          </p>
        </div>
      </div>

      <div className="submit-review-grid">
        <div className="full">
          <small>{t("submitTitleLabel")}</small>
          <strong>{state.title}</strong>
        </div>
        <div>
          <small>{t("category")}</small>
          <strong>{localizedDraft?.category || t("notAvailable")}</strong>
        </div>
        <div>
          <small>{t("taluka")}</small>
          <strong>
            {t("submitDistrictValue")} · {state.location.talukaName}
          </strong>
        </div>
        <div>
          <small>{t("status")}</small>
          <strong>{receipt?.status || t("notAvailable")}</strong>
        </div>
        <div>
          <small>{t("submitReceiptFilesLabel")}</small>
          <strong>
            {state.evidence.length === 0
              ? "0"
              : `${receipt?.uploadedEvidenceCount ?? 0} / ${state.evidence.length}`}
            {receipt && receipt.failedEvidenceCount > 0
              ? ` (${receipt.failedEvidenceCount} failed)`
              : ""}
          </strong>
        </div>
      </div>

      <div className="citizen-shell-actions">
        {receipt?.grievanceId && (
          <Link
            to={`/citizen/grievance/${receipt.grievanceId}`}
            className="citizen-page__button"
          >
            {t("viewDetails")}
            <ArrowRight size={16} aria-hidden="true" />
          </Link>
        )}
        <Link to="/citizen/dashboard" className="citizen-page__button secondary">
          <LayoutDashboard size={16} aria-hidden="true" />
          {t("backToDashboard")}
        </Link>
        <Link to="/citizen/grievances" className="citizen-page__button secondary">
          <FolderOpen size={16} aria-hidden="true" />
          {t("myGrievances")}
        </Link>
        <button type="button" className="citizen-page__button secondary" onClick={onReset}>
          <RotateCcw size={16} aria-hidden="true" />
          {t("submitReceiptAnotherBtn")}
        </button>
      </div>
    </section>
  );
}
