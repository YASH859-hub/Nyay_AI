import { useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  Eye,
  EyeOff,
  Globe,
  LockKeyhole,
  Mail,
  ShieldCheck,
  UserRound,
} from "lucide-react";
import { useLanguage } from "../i18n/LanguageContext";
import type { Language } from "../i18n/translations";
import { signUp } from "../api/supabase";
import PublicHeader from "../components/PublicHeader";
import { Alert, Button, Card } from "../components/ui";

export default function CitizenSignup() {
  const { language, setLanguage, t } = useLanguage();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [preferredLanguage, setPreferredLanguage] = useState<Language>(language);
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [consent, setConsent] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  function handleLanguageChange(next: Language) {
    setPreferredLanguage(next);
    setLanguage(next);
  }

  async function handleSignup(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSuccess("");

    const cleanName = name.trim();
    const cleanEmail = email.trim().toLowerCase();

    if (cleanName.length < 2 || cleanName.length > 120) {
      setError(t("signupNameError"));
      return;
    }
    if (password.length < 8) {
      setError(t("signupPasswordError"));
      return;
    }
    if (password !== confirmPassword) {
      setError(t("signupMismatchError"));
      return;
    }
    if (!consent) {
      setError(t("signupConsentRequired"));
      return;
    }

    setLoading(true);
    try {
      const { data, error: signupError } = await signUp(
        cleanEmail,
        password,
        cleanName,
        preferredLanguage,
      );
      if (signupError) throw signupError;

      if (data.session) {
        setSuccess(t("signupSuccessSession"));
      } else {
        setSuccess(t("signupSuccessEmailConfirm"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("signupGenericError"));
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="login-page teal">
      <div className="login-background" style={{ backgroundImage: 'url("/assets/citizen/image_1.png")' }} />
      <div className="login-overlay" />
      <PublicHeader variant="compact" />

      <section className="login-layout signup-layout">
        <div className="login-intro">
          <span className="login-tag">{t("district").toUpperCase()}</span>
          <h1>{t("signupHeading")}</h1>
          <p>{t("signupDescription")}</p>
          <div className="login-trust"><ShieldCheck size={18} aria-hidden="true" /> {t("signupTrust")}</div>
        </div>

        <Card className="login-card">
          <div className="login-card-icon"><UserRound size={23} aria-hidden="true" /></div>
          <h2>{t("signupCardTitle")}</h2>
          <p className="login-subtitle">{t("signupCardSubtitle")}</p>

          <form onSubmit={handleSignup} noValidate>
            <label htmlFor="signup-name">{t("fullName")}</label>
            <div className="input-wrap">
              <UserRound size={18} aria-hidden="true" />
              <input
                id="signup-name"
                autoComplete="name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("fullNamePlaceholder")}
                minLength={2}
                maxLength={120}
                aria-invalid={error === t("signupNameError")}
                aria-describedby={error ? "signup-form-error" : undefined}
                required
              />
            </div>

            <label htmlFor="signup-email">{t("email")}</label>
            <div className="input-wrap">
              <Mail size={18} aria-hidden="true" />
              <input
                id="signup-email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder={t("emailPlaceholder")}
                required
              />
            </div>

            <label htmlFor="signup-language">{t("preferredLanguage")}</label>
            <div className="input-wrap">
              <Globe size={18} aria-hidden="true" />
              <select
                id="signup-language"
                className="signup-select"
                value={preferredLanguage}
                onChange={(e) => handleLanguageChange(e.target.value as Language)}
              >
                <option value="en">{t("languageEnglish")}</option>
                <option value="hi">{t("languageHindi")}</option>
                <option value="mr">{t("languageMarathi")}</option>
              </select>
            </div>

            <label htmlFor="signup-password">{t("password")}</label>
            <div className="input-wrap">
              <LockKeyhole size={18} aria-hidden="true" />
              <input
                id="signup-password"
                type={showPassword ? "text" : "password"}
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={t("passwordMinHint")}
                minLength={8}
                aria-invalid={error === t("signupPasswordError")}
                aria-describedby={error ? "signup-form-error" : undefined}
                required
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowPassword((value) => !value)}
                aria-label={showPassword ? t("hidePassword") : t("showPassword")}
              >
                {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
              </button>
            </div>

            <label htmlFor="signup-confirm-password">{t("confirmPassword")}</label>
            <div className="input-wrap">
              <LockKeyhole size={18} aria-hidden="true" />
              <input
                id="signup-confirm-password"
                type={showConfirmPassword ? "text" : "password"}
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder={t("confirmPasswordPlaceholder")}
                aria-invalid={error === t("signupMismatchError")}
                aria-describedby={error ? "signup-form-error" : undefined}
                required
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowConfirmPassword((value) => !value)}
                aria-label={showConfirmPassword ? t("hidePassword") : t("showPassword")}
              >
                {showConfirmPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
              </button>
            </div>

            <label className="signup-consent" htmlFor="signup-consent">
              <input
                id="signup-consent"
                type="checkbox"
                checked={consent}
                onChange={(e) => setConsent(e.target.checked)}
                aria-invalid={error === t("signupConsentRequired")}
                aria-describedby={error ? "signup-form-error" : undefined}
                required
              />
              <span>{t("signupConsentLabel")}</span>
            </label>

            {error && (
              <div id="signup-form-error">
                <Alert>{error}</Alert>
              </div>
            )}
            {success && <Alert tone="success">{success}</Alert>}

            <Button className="login-submit" type="submit" disabled={loading}>
              {loading ? t("signupSubmitting") : t("signupCardTitle")} <ArrowRight size={18} aria-hidden="true" />
            </Button>
          </form>

          <div className="login-note">
            {t("alreadyHaveAccount")} <Link to="/login/citizen">{t("signIn")}</Link>
          </div>
          <div className="login-security"><ShieldCheck size={15} aria-hidden="true" /> {t("protected")}</div>
        </Card>
      </section>
      <div className="login-footer">© 2026 {t("copyright")}</div>
    </main>
  );
}
