import { FileText, Trash2 } from "lucide-react";
import { useLanguage } from "../../../i18n/LanguageContext";
import type { Language } from "../../../i18n/translations";
import FormField from "../FormField";
import VoiceInputPanel, { type VoiceTranscriptMeta } from "./VoiceInputPanel";
import {
  DESCRIPTION_MAX_LENGTH,
  TITLE_MAX_LENGTH,
  type SubmitValidationErrors,
} from "./submitTypes";

type ComplaintDescriptionSectionProps = {
  title: string;
  description: string;
  language: Language;
  errors: SubmitValidationErrors;
  onTitleChange: (value: string) => void;
  onDescriptionChange: (value: string) => void;
  onClearText: () => void;
};

export default function ComplaintDescriptionSection({
  title,
  description,
  language,
  errors,
  onTitleChange,
  onDescriptionChange,
  onClearText,
}: ComplaintDescriptionSectionProps) {
  const { t } = useLanguage();

  const languageLabel =
    language === "hi"
      ? t("languageHindi")
      : language === "mr"
        ? t("languageMarathi")
        : t("languageEnglish");

  function handleAcceptTranscript(transcript: string, meta?: VoiceTranscriptMeta) {
    const next = description.trim()
      ? `${description.trim()}\n${transcript}`
      : transcript;
    onDescriptionChange(next.slice(0, DESCRIPTION_MAX_LENGTH));
    if (!title.trim() && meta?.suggestedTitle?.trim()) {
      onTitleChange(meta.suggestedTitle.trim().slice(0, TITLE_MAX_LENGTH));
    }
  }

  return (
    <section className="submit-section" aria-labelledby="submit-sec-a">
      <div className="submit-section__header">
        <div className="submit-section__title-group">
          <span className="submit-section__icon" aria-hidden="true">
            <FileText size={18} />
          </span>
          <div>
            <h2 id="submit-sec-a" className="submit-section__title">
              {t("submitSectionATitle")}
            </h2>
            <p className="submit-section__subtitle">
              {t("submitSectionASubtitle")}
            </p>
          </div>
        </div>
        <span className="submit-section__badge">
          {t("submitLanguageLabel")}: {languageLabel}
        </span>
      </div>

      <div className="submit-stack" style={{ gap: 16 }}>
        <FormField
          id="submit-title"
          label={t("submitTitleLabel")}
          required
          error={errors.title}
        >
          <input
            id="submit-title"
            className="citizen-page__input"
            type="text"
            value={title}
            maxLength={TITLE_MAX_LENGTH}
            onChange={(event) => onTitleChange(event.target.value)}
            placeholder={t("submitTitlePlaceholder")}
            aria-invalid={Boolean(errors.title)}
            aria-describedby={errors.title ? "submit-title-error" : undefined}
          />
          <div className="submit-char-row">
            <span />
            <span>
              {title.length} / {TITLE_MAX_LENGTH}
            </span>
          </div>
        </FormField>

        <FormField
          id="submit-description"
          label={t("submitDescLabel")}
          required
          error={errors.description}
        >
          <textarea
            id="submit-description"
            className="citizen-page__textarea"
            rows={5}
            value={description}
            maxLength={DESCRIPTION_MAX_LENGTH}
            onChange={(event) => onDescriptionChange(event.target.value)}
            placeholder={t("submitDescPlaceholder")}
            aria-invalid={Boolean(errors.description)}
            aria-describedby={
              errors.description ? "submit-description-error" : undefined
            }
          />
          <div className="submit-char-row">
            <button
              type="button"
              className="citizen-page__button secondary"
              style={{ minHeight: 34, padding: "4px 12px", fontSize: 12 }}
              onClick={onClearText}
              disabled={!title && !description}
            >
              <Trash2 size={13} aria-hidden="true" />
              {t("submitClearText")}
            </button>
            <span>
              {description.length} / {DESCRIPTION_MAX_LENGTH}
            </span>
          </div>
        </FormField>
      </div>

      <VoiceInputPanel onAcceptTranscript={handleAcceptTranscript} />
    </section>
  );
}
