import { useState } from "react";
import { BrowserRouter, Routes, Route, Link } from "react-router-dom";
import {
  ArrowRight, ShieldCheck, Clock3, MapPin, Menu, X, Mail, LockKeyhole, Eye, EyeOff, ChevronRight,
  FileText, Users, CheckCircle2
} from "lucide-react";
import "./App.css";
import { useLanguage } from "./i18n/LanguageContext";
import LanguageSwitcher from "./i18n/LanguageSwitcher";
import { signIn, signOut } from "./api/supabase";
import { getCurrentUser } from "./api/auth";

function Landing() {
  const { t } = useLanguage();
  const [menuOpen, setMenuOpen] = useState(false);

  const portals = [
    { title: t("citizenPortal"), desc: t("citizenDescription"), path: "/login/citizen", color: "teal", icon: <Users size={25} /> },
    { title: t("officerPortal"), desc: t("officerDescription"), path: "/login/officer", color: "blue", icon: <FileText size={25} /> },
    { title: t("supervisorPortal"), desc: t("supervisorDescription"), path: "/login/supervisor", color: "purple", icon: <ShieldCheck size={25} /> },
  ];

  return (
    <main className="landing">
      <header className="topbar">
        <Link to="/" className="brand">
          <div className="brand-mark"><ShieldCheck size={25} /></div>
          <div><strong>NYAY SAATHI</strong><span>न्याय साथी</span></div>
        </Link>
        <button className="mobile-menu" onClick={() => setMenuOpen(!menuOpen)} aria-label="Toggle menu">
          {menuOpen ? <X /> : <Menu />}
        </button>
        <nav className={menuOpen ? "nav-links open" : "nav-links"}>
          <a href="#home" onClick={() => setMenuOpen(false)}>{t("home")}</a>
          <a href="#about" onClick={() => setMenuOpen(false)}>{t("about")}</a>
          <a href="#how" onClick={() => setMenuOpen(false)}>{t("howItWorks")}</a>
          <a href="#contact" onClick={() => setMenuOpen(false)}>{t("contact")}</a>
          <LanguageSwitcher />
        </nav>
      </header>

      <section className="hero" id="home">
        <div className="hero-photo" />
        <div className="hero-content">
          <div className="eyebrow"><span />{t("district")}</div>
          <h1>{t("heroTitle")}</h1>
          <p>{t("heroDescription")}</p>
          <div className="hero-benefits">
            <span><ShieldCheck size={16} />{t("secure")}</span>
            <span><Clock3 size={16} />{t("tracking")}</span>
            <span><CheckCircle2 size={16} />{t("accessible")}</span>
          </div>
          <a href="#portals" className="primary-button">{t("explore")} <ArrowRight size={18} /></a>
        </div>
        <div className="hero-location"><MapPin size={15} /> Nanded, Maharashtra</div>
      </section>

      <section className="portal-section" id="portals">
        <div className="section-heading">
          <span className="section-kicker">NYAY SAATHI</span>
          <h2>{t("choosePortal")}</h2>
          <p>{t("chooseDescription")}</p>
        </div>
        <div className="portal-grid">
          {portals.map((portal) => (
            <article className={`portal-card ${portal.color}`} key={portal.path}>
              <div className="portal-icon">{portal.icon}</div>
              <h3>{portal.title}</h3>
              <p>{portal.desc}</p>
              <Link to={portal.path} className="portal-link">{t("enterPortal")} <ArrowRight size={17} /></Link>
            </article>
          ))}
        </div>
      </section>

      <footer className="site-footer" id="contact">
        <div className="footer-brand"><ShieldCheck size={21} /> NYAY SAATHI</div>
        <span>{t("footer")}</span>
        <span>Built for accessible public service</span>
      </footer>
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

      setAuthSuccess("Authentication successful. Portal integration is next.");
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
      <Link to="/" className="login-brand">
        <ShieldCheck size={27} />
        <span>NYAY SAATHI<small>न्याय साथी</small></span>
      </Link>
      <div className="login-top-actions">
        <LanguageSwitcher />
        <Link to="/" className="back-home">← {t("backHome")}</Link>
      </div>

      <section className="login-layout">
        <div className="login-intro">
          <span className="login-tag">{t("district").toUpperCase()}</span>
          <h1>{t(config.heading)}</h1>
          <p>{t(config.description)}</p>
          <div className="login-trust"><ShieldCheck size={18} /> {t("governmentPlatform")}</div>
        </div>

        <div className="login-card">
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

            {authError && <p role="alert" className="auth-error">{authError}</p>}
            {authSuccess && <p role="status" className="auth-success">{authSuccess}</p>}
            <button className="login-submit" type="submit" disabled={loading}>
              {loading ? "Please wait..." : t(config.button)} <ChevronRight size={18} />
            </button>
          </form>

          <div className="login-note">{t(config.note)} <span>{t(config.link)}</span></div>
          <div className="login-security"><ShieldCheck size={15} /> {t("protected")}</div>
        </div>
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
        <Route path="/login/officer" element={<Login role="officer" />} />
        <Route path="/login/supervisor" element={<Login role="supervisor" />} />
        <Route path="*" element={<Landing />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;

