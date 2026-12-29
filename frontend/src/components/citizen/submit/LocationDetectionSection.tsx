import { MapPin, LocateFixed } from "lucide-react";
import { useLanguage } from "../../../i18n/LanguageContext";
import FormField from "../FormField";
import StateNotice from "../StateNotice";
import type { ResolvedLocationState } from "./submitTypes";

type LocationDetectionSectionProps = {
  location: ResolvedLocationState;
  talukaOptions: readonly string[];
  error?: string;
  onDetectGps: () => void;
  onTalukaChange: (taluka: string) => void;
  onDescriptionChange: (value: string) => void;
  onConfirmChange: (confirmed: boolean) => void;
};

export default function LocationDetectionSection({
  location,
  talukaOptions,
  error,
  onDetectGps,
  onTalukaChange,
  onDescriptionChange,
  onConfirmChange,
}: LocationDetectionSectionProps) {
  const { t } = useLanguage();

  return (
    <section className="submit-section" aria-labelledby="submit-sec-d">
      <div className="submit-section__header">
        <div className="submit-section__title-group">
          <span className="submit-section__icon" aria-hidden="true">
            <MapPin size={18} />
          </span>
          <div>
            <h2 id="submit-sec-d" className="submit-section__title">
              {t("submitSectionDTitle")}
            </h2>
            <p className="submit-section__subtitle">
              {t("submitSectionDSubtitle")}
            </p>
          </div>
        </div>
        <span className="submit-section__badge">
          {t("submitDistrictLabel")}: {t("submitDistrictValue")}
        </span>
      </div>

      <div className="submit-location-box">
        <div className="citizen-meta-row">
          <button
            type="button"
            className="citizen-page__button secondary"
            disabled={location.status === "locating"}
            onClick={onDetectGps}
          >
            <LocateFixed size={16} aria-hidden="true" />
            {location.status === "locating"
              ? t("submitLocatingBtn")
              : t("submitLocateBtn")}
          </button>
        </div>

        {location.status === "permission_denied" && (
          <StateNotice variant="error" message={t("submitLocationDenied")} />
        )}

        {location.status === "unavailable" && (
          <StateNotice
            variant="info"
            message={location.message || t("submitLocationUnavailable")}
          />
        )}

        {location.status === "resolved" && location.message && (
          <StateNotice variant="info" message={location.message} />
        )}

        <FormField
          id="submit-taluka"
          label={t("taluka")}
          required
          error={error}
        >
          <select
            id="submit-taluka"
            className="citizen-page__select"
            value={location.talukaName}
            onChange={(event) => onTalukaChange(event.target.value)}
            aria-invalid={Boolean(error)}
          >
            <option value="">{t("selectTaluka")}</option>
            {talukaOptions.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        </FormField>

        <FormField
          id="submit-location-desc"
          label={t("submitLocationDescLabel")}
        >
          <input
            id="submit-location-desc"
            className="citizen-page__input"
            type="text"
            value={location.locationDescription}
            maxLength={300}
            onChange={(event) => onDescriptionChange(event.target.value)}
            placeholder={t("submitLocationDescPlaceholder")}
          />
        </FormField>

        {location.talukaName && (
          <div className="submit-location-resolved">
            <div style={{ fontSize: 13, color: "#0f2547" }}>
              <strong>{t("submitDistrictValue")}</strong> ·{" "}
              <span>{location.talukaName}</span>
            </div>
            <label className="submit-checkbox-row" htmlFor="confirm-taluka">
              <input
                id="confirm-taluka"
                type="checkbox"
                checked={location.confirmed}
                onChange={(event) => onConfirmChange(event.target.checked)}
              />
              <span>{t("submitLocationConfirmLabel")}</span>
            </label>
          </div>
        )}
      </div>
    </section>
  );
}
