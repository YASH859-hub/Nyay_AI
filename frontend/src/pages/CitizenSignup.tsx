import { useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Eye, EyeOff, LockKeyhole, Mail, ShieldCheck, UserRound } from "lucide-react";
import { useLanguage } from "../i18n/LanguageContext";
import LanguageSwitcher from "../i18n/LanguageSwitcher";
import { signUp } from "../api/supabase";

export default function CitizenSignup() {
  const { t } = useLanguage();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  async function handleSignup(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSuccess("");

    const cleanName = name.trim();
    const cleanEmail = email.trim().toLowerCase();

    if (cleanName.length < 2 || cleanName.length > 120) {
      setError("Name must be between 2 and 120 characters.");
      return;
    }
    if (password.length < 8) {
      setError("Password must contain at least 8 characters.");
      return;
    }
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setLoading(true);
    try {
      const { data, error: signupError } = await signUp(cleanEmail, password, cleanName);
      if (signupError) throw signupError;

      if (data.session) {
        setSuccess("Account created successfully. Please sign in to continue.");
      } else {
        setSuccess("Account created. Please check your email and confirm your address before signing in.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Signup failed. Please try again.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="login-page teal">
      <div className="login-background" style={{ backgroundImage: 'url("/assets/citizen/image_1.png")' }} />
      <div className="login-overlay" />
      <Link to="/" className="login-brand">
        <ShieldCheck size={27} />
        <span>NYAY SAATHI<small>न्याय साथी</small></span>
      </Link>

      <div className="login-top-actions">
        <LanguageSwitcher />
        <Link to="/" className="back-home">← {t("backHome")}</Link>
      </div>

      <section className="login-layout signup-layout">
        <div className="login-intro">
          <span className="login-tag">{t("district").toUpperCase()}</span>
          <h1>Create your citizen account.</h1>
          <p>Register securely to submit grievances, track progress and receive updates from your district administration.</p>
          <div className="login-trust"><ShieldCheck size={18} /> Your information is protected and secure.</div>
        </div>

        <div className="login-card">
          <div className="login-card-icon"><UserRound size={23} /></div>
          <h2>Create Account</h2>
          <p className="login-subtitle">Enter your details to get started.</p>

          <form onSubmit={handleSignup}>
            <label htmlFor="signup-name">Full name</label>
            <div className="input-wrap">
              <UserRound size={18} />
              <input id="signup-name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Enter your full name" minLength={2} maxLength={120} required />
            </div>

            <label htmlFor="signup-email">{t("email")}</label>
            <div className="input-wrap">
              <Mail size={18} />
              <input id="signup-email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder={t("emailPlaceholder")} required />
            </div>

            <label htmlFor="signup-password">{t("password")}</label>
            <div className="input-wrap">
              <LockKeyhole size={18} />
              <input id="signup-password" type={showPassword ? "text" : "password"} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="At least 8 characters" minLength={8} required />
              <button type="button" className="password-toggle" onClick={() => setShowPassword((value) => !value)} aria-label={showPassword ? "Hide password" : "Show password"}>
                {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>
            </div>

            <label htmlFor="signup-confirm-password">Confirm password</label>
            <div className="input-wrap">
              <LockKeyhole size={18} />
              <input id="signup-confirm-password" type="password" autoComplete="new-password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} placeholder="Re-enter your password" required />
            </div>

            {error && <p role="alert" className="auth-error">{error}</p>}
            {success && <p role="status" className="auth-success">{success}</p>}

            <button className="login-submit" type="submit" disabled={loading}>
              {loading ? "Creating account..." : "Create Account"} <ArrowRight size={18} />
            </button>
          </form>

          <div className="login-note">
            Already have an account? <Link to="/login/citizen">Sign in</Link>
          </div>
          <div className="login-security"><ShieldCheck size={15} /> {t("protected")}</div>
        </div>
      </section>
      <div className="login-footer">© 2026 {t("copyright")}</div>
    </main>
  );
}
