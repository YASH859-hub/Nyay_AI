import { Sparkles } from "lucide-react";
import type { CategorySummary } from "../../../api/citizen";
import { useLanguage } from "../../../i18n/LanguageContext";
import { getLocalizedCategoryLabel } from "../../../i18n/masterLabels";
import FormField from "../FormField";
import StateNotice from "../StateNotice";
import type { AiClassificationDraft } from "./submitTypes";

type AiClassificationCardProps = {
  aiDraft: AiClassificationDraft | null;
  categories: CategorySummary[];
  canAnalyze: boolean;
  analyzing: boolean;
  error?: string;
  onAnalyze: () => void;
  onSelectCategory: (categoryId: string) => void;
  onApplySuggestedTitle: (title: string) => void;
};

export default function AiClassificationCard({
  aiDraft,
  categories,
  canAnalyze,
  analyzing,
  error,
  onAnalyze,
  onSelectCategory,
  onApplySuggestedTitle,
}: AiClassificationCardProps) {
  const { language, t } = useLanguage();
  const localizedDraft = aiDraft
    ? getLocalizedCategoryLabel(
        aiDraft.categoryId,
        aiDraft.category,
        aiDraft.subcategory,
        language,
      )
    : null;

  return (
    <section className="submit-section" aria-labelledby="submit-sec-b">
      <div className="submit-section__header">
        <div className="submit-section__title-group">
          <span className="submit-section__icon submit-section__icon--teal" aria-hidden="true">
            <Sparkles size={18} />
          </span>
          <div>
            <h2 id="submit-sec-b" className="submit-section__title">
              {t("submitSectionBTitle")}
            </h2>
            <p className="submit-section__subtitle">
              {t("submitSectionBSubtitle")}
            </p>
          </div>
        </div>
        <span className="submit-section__badge submit-section__badge--ai">
          <Sparkles size={12} aria-hidden="true" />
          {t("submitAiBadge")}
        </span>
      </div>

      <div className="citizen-meta-row" style={{ marginBottom: 14 }}>
        <button
          type="button"
          className="citizen-page__button"
          disabled={!canAnalyze || analyzing}
          onClick={onAnalyze}
        >
          <Sparkles size={16} aria-hidden="true" />
          {analyzing
            ? t("pleaseWait")
            : aiDraft
              ? t("submitAiRefreshBtn")
              : t("submitAiAnalyzeBtn")}
        </button>
      </div>

      <FormField id="submit-category" label={t("category")} required>
        <select
          id="submit-category"
          className="citizen-page__select"
          value={aiDraft?.categoryId || ""}
          onChange={(event) => onSelectCategory(event.target.value)}
        >
          <option value="">— {t("category")} —</option>
          {categories.map((item) => {
            const localized = getLocalizedCategoryLabel(
              item.category_id,
              item.category,
              item.subcategory,
              language,
            );
            return (
              <option key={item.category_id} value={item.category_id}>
                {localized.category} · {localized.subcategory}
              </option>
            );
          })}
        </select>
      </FormField>

      {error && (
        <div style={{ marginTop: 12 }}>
          <StateNotice variant="error" message={error} />
        </div>
      )}

      {!aiDraft ? (
        <div style={{ marginTop: 14 }}>
          <StateNotice variant="empty" message={t("submitAiEmpty")} />
        </div>
      ) : (
        <>
          <div className="submit-ai-grid">
            <div className="submit-ai-item">
              <small>{t("category")}</small>
              <strong>{localizedDraft?.category ?? aiDraft.category}</strong>
            </div>
            <div className="submit-ai-item">
              <small>{t("subcategory")}</small>
              <strong>{localizedDraft?.subcategory ?? aiDraft.subcategory}</strong>
            </div>
            <div className="submit-ai-item">
              <small>{t("submitAiDepartment")}</small>
              <strong>{aiDraft.departmentName}</strong>
            </div>
            <div className="submit-ai-item">
              <small>{t("submitAiSla")}</small>
              <strong>
                {aiDraft.slaDays
                  ? `${aiDraft.slaDays} ${t("daysUnit")}`
                  : t("notAvailable")}
              </strong>
            </div>
          </div>

          {aiDraft.suggestedTitle && (
            <div className="citizen-shell-actions">
              <button
                type="button"
                className="citizen-page__button secondary"
                onClick={() => onApplySuggestedTitle(aiDraft.suggestedTitle!)}
              >
                {t("submitAiApplyTitle")}
              </button>
            </div>
          )}

          {aiDraft.clarificationHint && (
            <div style={{ marginTop: 12 }}>
              <StateNotice variant="info" message={aiDraft.clarificationHint} />
            </div>
          )}
        </>
      )}
    </section>
  );
}
