import { useEffect, useState } from "react";
import { ArrowLeft, Save } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import FormField from "../../components/citizen/FormField";
import StateNotice from "../../components/citizen/StateNotice";
import {
  citizenApi,
  getAllTalukas,
  type CitizenProfile as CitizenProfileData,
  type TalukaSummary,
} from "../../api/citizen";
import { isSupabaseConfigured } from "../../api/supabase";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import { useAuth } from "../../auth/AuthContext";

export default function CitizenProfile() {
  const { language, setLanguage, t } = useLanguage();
  const { refreshUser } = useAuth();
  const configured = isSupabaseConfigured();

  const [profile, setProfile] = useState<CitizenProfileData | null>(null);
  const [talukas, setTalukas] = useState<TalukaSummary[]>([]);
  const [displayName, setDisplayName] = useState("");
  const [preferredLanguage, setPreferredLanguage] = useState<Language>(language);
  const [talukaName, setTalukaName] = useState("");
  const [loading, setLoading] = useState(configured);
  const [loadError, setLoadError] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveMessage, setSaveMessage] = useState("");
  const [saveError, setSaveError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const loadErrorText = t("profileLoadError");

  useEffect(() => {
    if (!configured) return;
    let active = true;

    Promise.all([citizenApi.getProfile(), getAllTalukas()])
      .then(([profileRes, talukasRes]) => {
        if (!active) return;
        const data = profileRes.data;
        setProfile(data);
        setDisplayName(data.display_name ?? "");
        setPreferredLanguage(data.preferred_language);
        setTalukaName(data.taluka_name ?? "");
        setTalukas(talukasRes.items);
      })
      .catch(() => {
        if (active) setLoadError(loadErrorText);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [configured, attempt, loadErrorText]);

  async function handleSave(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaveMessage("");
    setSaveError("");

    const cleanName = displayName.trim();
    if (cleanName && (cleanName.length < 2 || cleanName.length > 120)) {
      setSaveError(t("signupNameError"));
      return;
    }

    setSaving(true);
    try {
      const response = await citizenApi.updateProfile({
        display_name: cleanName || undefined,
        preferred_language: preferredLanguage,
        taluka_name: talukaName || undefined,
      });
      setProfile(response.data);
      setLanguage(response.data.preferred_language);
      setSaveMessage(t("profileSaveSuccess"));
      void refreshUser().catch(() => {
        setSaveError(t("profileIdentityRefreshError"));
      });
    } catch {
      setSaveError(t("profileSaveError"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <CitizenPageShell active="profile">
      <Link to="/citizen/dashboard" className="citizen-page__back">
        <ArrowLeft size={16} aria-hidden="true" />
        {t("backToDashboard")}
      </Link>

      <section className="citizen-page__heading">
        <h1>{t("profileTitle")}</h1>
        <p>{t("profileSubtitle")}</p>
      </section>

      {!configured ? (
        <StateNotice variant="dev-preview" message={t("devPreviewBanner")} />
      ) : loading ? (
        <StateNotice variant="loading" message={t("profileLoading")} />
      ) : loadError ? (
        <StateNotice
          variant="error"
          message={loadError}
          actionLabel={t("retry")}
          onAction={() => {
            setLoading(true);
            setLoadError("");
            setAttempt((value) => value + 1);
          }}
        />
      ) : (
        <section className="citizen-page__card">
          <h2 className="citizen-section-title">{t("profileEditHeading")}</h2>

          {profile && !profile.profile_complete && (
            <div style={{ marginBottom: 16 }}>
              <StateNotice
                variant="info"
                title={t("profileIncompleteTitle")}
                message={t("profileIncompleteBody")}
              />
            </div>
          )}

          <form className="citizen-profile-form" onSubmit={handleSave} noValidate>
            <FormField id="profile-display-name" label={t("fullName")}>
              <input
                id="profile-display-name"
                className="citizen-page__input"
                type="text"
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
                placeholder={t("fullNamePlaceholder")}
                minLength={2}
                maxLength={120}
              />
            </FormField>

            <FormField id="profile-language" label={t("preferredLanguage")} required>
              <select
                id="profile-language"
                className="citizen-page__select"
                value={preferredLanguage}
                onChange={(event) =>
                  setPreferredLanguage(event.target.value as Language)
                }
              >
                <option value="en">{t("languageEnglish")}</option>
                <option value="hi">{t("languageHindi")}</option>
                <option value="mr">{t("languageMarathi")}</option>
              </select>
            </FormField>

            <FormField id="profile-taluka" label={t("taluka")}>
              <select
                id="profile-taluka"
                className="citizen-page__select"
                value={talukaName}
                onChange={(event) => setTalukaName(event.target.value)}
              >
                <option value="">{t("selectTaluka")}</option>
                {talukas.map((item) => (
                  <option key={item.name} value={item.name}>
                    {item.name}
                  </option>
                ))}
              </select>
            </FormField>

            {saveError && <StateNotice variant="error" message={saveError} />}
            {saveMessage && <StateNotice variant="info" message={saveMessage} />}

            <div className="citizen-page__actions" style={{ justifyContent: "flex-start" }}>
              <button
                type="submit"
                className="citizen-page__button"
                disabled={saving || !configured}
              >
                <Save size={16} aria-hidden="true" />
                {saving ? t("profileSaving") : t("profileSave")}
              </button>
            </div>
          </form>

          <p className="citizen-profile-note">{t("profileAccountNote")}</p>
        </section>
      )}
    </CitizenPageShell>
  );
}
