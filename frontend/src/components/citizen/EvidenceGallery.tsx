import { useEffect, useState } from "react";
import { ExternalLink, Eye } from "lucide-react";
import { citizenApi, type AttachmentItem } from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";
import { formatFileSize } from "./submit/submitTypes";
import StateNotice from "./StateNotice";

type EvidenceGalleryProps = {
  grievanceId: string;
};

export default function EvidenceGallery({ grievanceId }: EvidenceGalleryProps) {
  const { t } = useLanguage();
  const [items, setItems] = useState<AttachmentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [previewUrls, setPreviewUrls] = useState<Record<string, string>>({});
  const [loadingPreviewId, setLoadingPreviewId] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    citizenApi
      .getAttachments(grievanceId, { page: 1, page_size: 20 })
      .then((response) => {
        if (active) setItems(response.data.items);
      })
      .catch(() => {
        if (active) setError("Supporting evidence is currently unavailable.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [grievanceId]);

  async function loadPreview(attachmentId: string) {
    setLoadingPreviewId(attachmentId);
    try {
      const response = await citizenApi.getAttachmentAccess(attachmentId, "full");
      setPreviewUrls((prev) => ({
        ...prev,
        [attachmentId]: response.data.access_url,
      }));
    } catch {
      setError("Could not generate a preview link for this attachment.");
    } finally {
      setLoadingPreviewId(null);
    }
  }

  if (loading) {
    return <StateNotice variant="loading" message={t("loadingGrievances")} />;
  }

  if (error) {
    return <StateNotice variant="info" message={error} />;
  }

  if (items.length === 0) {
    return <StateNotice variant="empty" message={t("submitNoEvidenceSelected")} />;
  }

  return (
    <div className="submit-evidence-list" style={{ marginTop: 0 }}>
      {items.map((item) => {
        const signedUrl = previewUrls[item.attachment_id];
        return (
          <article key={item.attachment_id} className="submit-evidence-item">
            {signedUrl ? (
              <img
                src={signedUrl}
                alt={item.caption || item.evidence_type}
                className="submit-evidence-thumb"
              />
            ) : (
              <div
                className="submit-evidence-thumb"
                style={{ display: "grid", placeItems: "center", fontSize: 12, color: "#64748b" }}
              >
                {item.mime_type}
              </div>
            )}
            <div className="submit-evidence-meta">
              <strong>{item.caption || item.evidence_type}</strong>
              <span>{formatFileSize(item.file_size_bytes)}</span>
              {item.access_allowed && !signedUrl && (
                <button
                  type="button"
                  className="citizen-page__button secondary"
                  style={{ minHeight: 34, padding: "4px 10px", fontSize: 12, marginTop: 4 }}
                  disabled={loadingPreviewId === item.attachment_id}
                  onClick={() => void loadPreview(item.attachment_id)}
                >
                  <Eye size={13} aria-hidden="true" />
                  {loadingPreviewId === item.attachment_id ? t("pleaseWait") : t("viewDetails")}
                </button>
              )}
              {signedUrl && (
                <a
                  href={signedUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="citizen-page__button secondary"
                  style={{ minHeight: 34, padding: "4px 10px", fontSize: 12, marginTop: 4 }}
                >
                  <ExternalLink size={13} aria-hidden="true" />
                  {t("viewDetails")}
                </a>
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}
