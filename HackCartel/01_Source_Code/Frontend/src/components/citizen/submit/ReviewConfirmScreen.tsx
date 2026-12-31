import { ArrowLeft, CheckCircle2, Edit3 } from "lucide-react";
import { useLanguage } from "../../../i18n/LanguageContext";
import { getLocalizedCategoryLabel } from "../../../i18n/masterLabels";
import StateNotice from "../StateNotice";
import {
  formatFileSize,
  type SubmitFormState,
  type SubmitValidationErrors,
} from "./submitTypes";

type ReviewConfirmScreenProps = {
  state: SubmitFormState;
  errors: SubmitValidationErrors;
  submitting: boolean;
  onConfirmChange: (confirmed: boolean) => void;
  onEditBack: () => void;
  onSubmit: () => void;
};

export default function ReviewConfirmScreen({
  state,
  errors,
  submitting,
  onConfirmChange,
  onEditBack,
  onSubmit,
}: ReviewConfirmScreenProps) {
  const { language, t } = useLanguage();
  const localizedDraft = state.aiDraft
    ? getLocalizedCategoryLabel(
        state.aiDraft.categoryId,
        state.aiDraft.category,
        state.aiDraft.subcategory,
        language,
      )
    : null;

  const languageLabel =
    state.language === "hi"
      ? t("languageHindi")
      : state.language === "mr"
        ? t("languageMarathi")
        : t("languageEnglish");

  return (
    <div className="submit-stack">
      <section className="submit-section">
        <div className="submit-section__header">
          <div>
            <h2 className="submit-section__title">{t("submitReviewHeading")}</h2>
            <p className="submit-section__subtitle">{t("submitReviewSubtitle")}</p>
          </div>
          <button
            type="button"
            className="citizen-page__button secondary"
            onClick={onEditBack}
            disabled={submitting}
          >
            <Edit3 size={15} aria-hidden="true" />
            {t("submitEditBackBtn")}
          </button>
        </div>

        <div className="submit-review-grid">
          <div className="full">
            <small>{t("submitTitleLabel")}</small>
            <strong>{state.title}</strong>
          </div>
          <div className="full">
            <small>{t("submitDescLabel")}</small>
            <p>{state.description}</p>
          </div>
          <div>
            <small>{t("category")}</small>
            <strong>{localizedDraft?.category || t("notAvailable")}</strong>
          </div>
          <div>
            <small>{t("subcategory")}</small>
            <strong>{localizedDraft?.subcategory || t("notAvailable")}</strong>
          </div>
          <div>
            <small>{t("submitAiDepartment")}</small>
            <strong>{state.aiDraft?.departmentName || t("notAvailable")}</strong>
          </div>
          <div>
            <small>{t("submitLanguageLabel")}</small>
            <strong>{languageLabel}</strong>
          </div>
          <div>
            <small>{t("taluka")}</small>
            <strong>
              {t("submitDistrictValue")} · {state.location.talukaName}
            </strong>
          </div>
          <div>
            <small>{t("submitLocationDescLabel")}</small>
            <strong>{state.location.locationDescription || t("notAvailable")}</strong>
          </div>
          <div className="full">
            <small>{t("evidenceSectionTitle")}</small>
            {state.evidence.length === 0 ? (
              <strong>{t("submitNoEvidenceSelected")}</strong>
            ) : (
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {state.evidence.map((item) => (
                  <li key={item.id} style={{ fontSize: 13, marginBottom: 4 }}>
                    <strong>{item.name}</strong> ({formatFileSize(item.sizeBytes)})
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </section>

      <section className="submit-section">
        <div className="submit-confirmation-box">
          <label className="submit-checkbox-row" htmlFor="submit-final-confirm">
            <input
              id="submit-final-confirm"
              type="checkbox"
              checked={state.confirmed}
              onChange={(event) => onConfirmChange(event.target.checked)}
              aria-invalid={Boolean(errors.confirmation)}
            />
            <span>{t("submitConfirmDeclaration")}</span>
          </label>
        </div>

        {errors.confirmation && (
          <div style={{ marginTop: 12 }}>
            <StateNotice variant="error" message={errors.confirmation} />
          </div>
        )}

        <div className="submit-footer-bar" style={{ marginTop: 16, border: 0, padding: 0 }}>
          <button
            type="button"
            className="citizen-page__button secondary"
            onClick={onEditBack}
            disabled={submitting}
          >
            <ArrowLeft size={16} aria-hidden="true" />
            {t("submitEditBackBtn")}
          </button>
          <button
            type="button"
            className="citizen-page__button"
            disabled={submitting}
            onClick={onSubmit}
          >
            <CheckCircle2 size={16} aria-hidden="true" />
            {submitting ? t("submitSubmittingBtn") : t("submitFinalBtn")}
          </button>
        </div>
      </section>
    </div>
  );
}
