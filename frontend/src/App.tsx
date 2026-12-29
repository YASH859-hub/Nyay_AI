import { useState } from "react";
import { BrowserRouter, Routes, Route, Link } from "react-router-dom";
import {
  ShieldCheck, Clock3, Mail, LockKeyhole, Eye, EyeOff, ChevronRight,
  Users, CheckCircle2
} from "lucide-react";
import "./App.css";
import "./foundation.css";
import { useLanguage } from "./i18n/LanguageContext";
import { signIn, signOut } from "./api/supabase";
import { getCurrentUser } from "./api/auth";
import CitizenSignup from "./pages/CitizenSignup";
import Administration from "./pages/Administration";
import CitizenDashboard from "./pages/citizen/CitizenDashboard";
import SubmitGrievance from "./pages/citizen/SubmitGrievance";
import MyGrievances from "./pages/citizen/MyGrievances";
import GrievanceDetails from "./pages/citizen/GrievanceDetails";
import TrackGrievance from "./pages/citizen/TrackGrievance";
import PublicHeader from "./components/PublicHeader";
import PortalCard from "./components/PortalCard";
import { Alert, Button, Card } from "./components/ui";

function Landing() {
  const { t } = useLanguage();

  return (
    <main className="public-page public-landing">
      <PublicHeader variant="landing" />
      <section className="public-landing__hero" id="home">
        <div className="public-landing__backdrop" aria-hidden="true" />
        <div className="public-landing__content">
          <div className="public-landing__copy" id="about">
            <span className="public-landing__badge">
              <ShieldCheck size={17} />
              {t("district")}
            </span>
            <h1 className="public-landing__title">{t("heroTitle")}</h1>
            <p className="public-landing__description">{t("heroDescription")}</p>
            <div className="public-landing__benefits">
              <span className="public-landing__benefit"><CheckCircle2 size={16} />{t("secure")}</span>
              <span className="public-landing__benefit"><Clock3 size={16} />{t("tracking")}</span>
              <span className="public-landing__benefit"><ShieldCheck size={16} />{t("accessible")}</span>
            </div>
          </div>

          <section
            className="public-portal-grid"
            id="how"
            aria-label={t("portalAccess")}
          >
            <PortalCard
              role="citizen"
              title={t("citizenPortal")}
              tag={t("citizenTag")}
              description={t("citizenDescription")}
              loginLabel={t("signIn")}
              path="/login/citizen"
              icon={<Users size={22} />}
              secondaryLabel={t("createAccount")}
              secondaryPath="/signup/citizen"
            />
          </section>
          <footer className="public-landing__footer" id="contact">
            <span>NYAY SAATHI</span>
            <span>{t("footer")}</span>
          </footer>
        </div>
      </section>
    </main>
  );
}

const loginConfig = {
  citizen: {
    title: "citizenLogin", subtitle: "citizenWelcome",
    heading: "citizenHeading", description: "citizenLoginDescription",
    label: "email", placeholder: "emailPlaceholder", button: "continue",
    color: "teal", image: "/assets/citizen/image_1.png",
    note: "newCitizen", link: "createAccount",
  },
  officer: {
    title: "officerLogin", subtitle: "officerWelcome",
    heading: "officerHeading", description: "officerLoginDescription",
    label: "officialEmail", placeholder: "officialEmailPlaceholder", button: "signIn",
    color: "blue", image: "/assets/officer/image_1.png",
    note: "needAccess", link: "contactAdmin",
  },
  supervisor: {
    title: "supervisorLogin", subtitle: "supervisorWelcome",
    heading: "supervisorHeading", description: "supervisorLoginDescription",
    label: "officialEmail", placeholder: "officialEmailPlaceholder", button: "signIn",
    color: "purple", image: "/assets/supervisor/image_1.png",
    note: "needAccess", link: "contactAdmin",
  },
  admin: {
    title: "adminLogin", subtitle: "adminWelcome",
    heading: "adminHeading", description: "adminLoginDescription",
    label: "officialEmail", placeholder: "officialEmailPlaceholder", button: "signIn",
    color: "dark", image: "/assets/nanded/image_1.png",
    note: "needAccess", link: "contactAdmin",
  },
} as const;

function Login({ role }: { role: keyof typeof loginConfig }) {
  const { t } = useLanguage();
  const config = loginConfig[role];
  const [showPassword, setShowPassword] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [authError, setAuthError] = useState("");
  const [authSuccess, setAuthSuccess] = useState("");

  async function handleLogin(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setLoading(true);
    setAuthError("");
    setAuthSuccess("");

    try {
      const { error } = await signIn(email.trim(), password);
      if (error) throw error;

      const user = await getCurrentUser();

      if (!user.is_active) {
        await signOut();
        throw new Error("Your account is inactive. Please contact the administrator.");
      }

      const allowed =
        role === "citizen"
          ? user.platform_role === "CITIZEN"
          : role === "admin"
            ? user.platform_role === "ADMIN"
            : user.platform_role === "STAFF" &&
            user.department_memberships.some((m) =>
              role === "officer"
                ? m.department_role === "OFFICER"
                : m.department_role === "SUPERVISOR"
            );

      if (!allowed) {
        await signOut();
        throw new Error("This account does not have access to the selected portal.");
      }

      if (role === "citizen") { window.location.href = "/citizen/dashboard"; return; }
      setAuthSuccess("Authentication successful.");
    } catch (error) {
      setAuthError(
        error instanceof Error
          ? error.message
          : "Login failed. Please check your credentials and try again."
      );
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className={`login-page ${config.color}`}>
      <div className="login-background" style={{ backgroundImage: `url("${config.image}")` }} />
      <div className="login-overlay" />
      <PublicHeader variant="compact" />

      <section className="login-layout">
        <div className="login-intro">
          <span className="login-tag">{t("district").toUpperCase()}</span>
          <h1>{t(config.heading)}</h1>
          <p>{t(config.description)}</p>
          <div className="login-trust"><ShieldCheck size={18} /> {t("governmentPlatform")}</div>
        </div>

        <Card className="login-card">
          <div className="login-card-icon"><LockKeyhole size={23} /></div>
          <h2>{t(config.title)}</h2>
          <p className="login-subtitle">{t(config.subtitle)}</p>

          <form onSubmit={handleLogin}>
            <label htmlFor="email">{t(config.label)}</label>
            <div className="input-wrap">
              <Mail size={18} />
              <input id="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder={t(config.placeholder)} required />
            </div>

            <label htmlFor="password">{t("password")}</label>
            <div className="input-wrap">
              <LockKeyhole size={18} />
              <input id="password" type={showPassword ? "text" : "password"} value={password} onChange={(e) => setPassword(e.target.value)} placeholder={t("passwordPlaceholder")} required />
              <button type="button" className="password-toggle" onClick={() => setShowPassword(!showPassword)} aria-label="Toggle password visibility">
                {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>
            </div>

            <div className="form-meta">
              <label className="remember"><input type="checkbox" /> {t("rememberMe")}</label>
              <button type="button" className="forgot">{t("forgotPassword")}</button>
            </div>

            {authError && <Alert>{authError}</Alert>}
            {authSuccess && <Alert tone="success">{authSuccess}</Alert>}
            <Button className="login-submit" type="submit" disabled={loading}>
              {loading ? "Please wait..." : t(config.button)} <ChevronRight size={18} />
            </Button>
          </form>

          <div className="login-note">{t(config.note)} {role === "citizen" ? <Link to="/signup/citizen">{t(config.link)}</Link> : <span>{t(config.link)}</span>}</div>
          <div className="login-security"><ShieldCheck size={15} /> {t("protected")}</div>
        </Card>
      </section>
      <div className="login-footer">© 2026 {t("copyright")}</div>
    </main>
  );
}

function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/login/citizen" element={<Login role="citizen" />} />
        <Route path="/signup/citizen" element={<CitizenSignup />} />
        <Route path="/citizen/dashboard" element={<CitizenDashboard />} />
        <Route path="/citizen/submit" element={<SubmitGrievance />} />
        <Route path="/citizen/grievances" element={<MyGrievances />} />
        <Route path="/citizen/grievance/:id" element={<GrievanceDetails />} />
        <Route path="/citizen/track" element={<TrackGrievance />} />
        <Route path="/administration" element={<Administration />} />
        <Route path="/login/officer" element={<Login role="officer" />} />
        <Route path="/login/supervisor" element={<Login role="supervisor" />} />
        <Route path="/login/admin" element={<Login role="admin" />} />
        <Route path="*" element={<Landing />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;

