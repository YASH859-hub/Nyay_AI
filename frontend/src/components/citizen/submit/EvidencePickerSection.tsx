import { useRef, useState } from "react";
import { ImagePlus, Trash2 } from "lucide-react";
import { useLanguage } from "../../../i18n/LanguageContext";
import StateNotice from "../StateNotice";
import {
  ACCEPTED_IMAGE_TYPES,
  formatFileSize,
  MAX_EVIDENCE_FILE_BYTES,
  MAX_EVIDENCE_FILES,
  type SelectedEvidenceItem,
} from "./submitTypes";

type EvidencePickerSectionProps = {
  items: SelectedEvidenceItem[];
  onAddFiles: (files: File[]) => void;
  onRemoveFile: (id: string) => void;
};

export default function EvidencePickerSection({
  items,
  onAddFiles,
  onRemoveFile,
}: EvidencePickerSectionProps) {
  const { t } = useLanguage();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [error, setError] = useState("");

  function handleSelection(event: React.ChangeEvent<HTMLInputElement>) {
    const fileList = event.target.files;
    if (!fileList || fileList.length === 0) return;
    setError("");

    const remaining = MAX_EVIDENCE_FILES - items.length;
    if (fileList.length > remaining) {
      setError(t("submitEvidenceCountError"));
      event.target.value = "";
      return;
    }

    const accepted: File[] = [];
    for (const file of Array.from(fileList)) {
      if (!ACCEPTED_IMAGE_TYPES.includes(file.type as (typeof ACCEPTED_IMAGE_TYPES)[number])) {
        setError(t("submitEvidenceTypeError"));
        event.target.value = "";
        return;
      }
      if (file.size > MAX_EVIDENCE_FILE_BYTES) {
        setError(t("submitEvidenceSizeError"));
        event.target.value = "";
        return;
      }
      accepted.push(file);
    }

    onAddFiles(accepted);
    event.target.value = "";
  }

  return (
    <section className="submit-section" aria-labelledby="submit-sec-c">
      <div className="submit-section__header">
        <div className="submit-section__title-group">
          <span className="submit-section__icon" aria-hidden="true">
            <ImagePlus size={18} />
          </span>
          <div>
            <h2 id="submit-sec-c" className="submit-section__title">
              {t("submitSectionCTitle")}
            </h2>
            <p className="submit-section__subtitle">
              {t("submitSectionCSubtitle")}
            </p>
          </div>
        </div>
        <span className="submit-section__badge">
          {items.length} / {MAX_EVIDENCE_FILES} {t("submitSelectedCount")}
        </span>
      </div>

      <div className="submit-evidence-drop">
        <ImagePlus size={24} aria-hidden="true" />
        <p style={{ margin: 0, fontSize: 13 }}>{t("submitEvidenceDropHint")}</p>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPTED_IMAGE_TYPES.join(",")}
          multiple
          hidden
          onChange={handleSelection}
        />
        <button
          type="button"
          className="citizen-page__button secondary"
          disabled={items.length >= MAX_EVIDENCE_FILES}
          onClick={() => inputRef.current?.click()}
        >
          <ImagePlus size={16} aria-hidden="true" />
          {t("submitEvidencePickBtn")}
        </button>
      </div>

      {error && (
        <div style={{ marginTop: 12 }}>
          <StateNotice variant="error" message={error} />
        </div>
      )}

      {items.length > 0 && (
        <div className="submit-evidence-list">
          {items.map((item) => (
            <article key={item.id} className="submit-evidence-item">
              <img
                src={item.previewUrl}
                alt={item.name}
                className="submit-evidence-thumb"
              />
              <div className="submit-evidence-meta">
                <strong title={item.name}>{item.name}</strong>
                <span>{formatFileSize(item.sizeBytes)}</span>
                <button
                  type="button"
                  className="citizen-page__button secondary"
                  style={{ minHeight: 34, padding: "4px 10px", fontSize: 12, marginTop: 4 }}
                  onClick={() => onRemoveFile(item.id)}
                >
                  <Trash2 size={13} aria-hidden="true" />
                  {t("submitEvidenceRemove")}
                </button>
              </div>
            </article>
          ))}
        </div>
      )}

      <div style={{ marginTop: 14 }}>
        <StateNotice variant="info" message={t("submitEvidencePhaseBNote")} />
      </div>
    </section>
  );
}
