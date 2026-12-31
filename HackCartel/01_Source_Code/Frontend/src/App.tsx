import { useState } from "react";
import { BrowserRouter, Routes, Route, Link, useNavigate } from "react-router-dom";
import {
  ArrowRight, ShieldCheck, Clock3, MapPin, Menu, X, Mail, LockKeyhole, Eye, EyeOff, ChevronRight,
  Users, CheckCircle2
} from "lucide-react";
import "./App.css";
import "./foundation.css";
import { useLanguage } from "./i18n/LanguageContext";
import LanguageSwitcher from "./i18n/LanguageSwitcher";
import { signIn, signOut } from "./api/supabase";
import { getCurrentUser } from "./api/auth";
import CitizenSignup from "./pages/CitizenSignup";
import Administration from "./pages/Administration";
import CitizenDashboard from "./pages/citizen/CitizenDashboard";
import SubmitGrievance from "./pages/citizen/SubmitGrievance";
import MyGrievances from "./pages/citizen/MyGrievances";
import CitizenGrievanceDetails from "./pages/citizen/GrievanceDetails";
import UpdateGrievance from "./pages/officer/UpdateGrievance";
import OfficerGrievanceDetails from "./pages/officer/GrievanceDetails";
import TrackGrievance from "./pages/citizen/TrackGrievance";
import CitizenProfile from "./pages/citizen/CitizenProfile";
import HelpSupport from "./pages/citizen/HelpSupport";
import CitizenProtectedRoute from "./components/citizen/CitizenProtectedRoute";
import PublicHeader from "./components/PublicHeader";
import { Alert, Button, Card } from "./components/ui";
import { useAuth } from "./auth/AuthContext";
import OfficerProtectedRoute from "./auth/OfficerProtectedRoute";
import OfficerDashboard from "./pages/officer/OfficerDashboard";
import DepartmentQueue from "./pages/officer/DepartmentQueue";
import AssignedToMe from "./pages/officer/AssignedToMe";
import Escalations from "./pages/officer/Escalations";
import ReportsAnalytics from "./pages/officer/ReportsAnalytics";
import MyProfile from "./pages/officer/MyProfile";
import Notifications from "./pages/officer/Notifications";
import OfficerPageShell from "./components/officer/OfficerPageShell";
import SupervisorProtectedRoute from "./auth/SupervisorProtectedRoute";
import SupervisorPageShell from "./components/supervisor/SupervisorPageShell";
import SupervisorDashboard from "./pages/supervisor/SupervisorDashboard";
import DepartmentOverview from "./pages/supervisor/DepartmentOverview";
import GrievanceMonitoring from "./pages/supervisor/GrievanceMonitoring";
import OfficerManagement from "./pages/supervisor/OfficerManagement";
import AssignmentReassignment from "./pages/supervisor/AssignmentReassignment";
import EscalationManagement from "./pages/supervisor/EscalationManagement";
import SupervisorReports from "./pages/supervisor/SupervisorReports";
import SupervisorNotifications from "./pages/supervisor/SupervisorNotifications";
import SupervisorProfile from "./pages/supervisor/SupervisorProfile";
import AdminProtectedRoute from "./auth/AdminProtectedRoute";
import AdminPageShell from "./components/admin/AdminPageShell";
import AdminDashboard from "./pages/admin/AdminDashboard";
import AdminStaffManagement from "./pages/admin/AdminStaffManagement";
import AdminAssignments from "./pages/admin/AdminAssignments";
import AdminGrievances from "./pages/admin/AdminGrievances";
import AdminGrievanceDetail from "./pages/admin/AdminGrievanceDetail";
import AdminDepartments from "./pages/admin/AdminDepartments";
import AdminEscalations from "./pages/admin/AdminEscalations";
import AdminTasks from "./pages/admin/AdminTasks";
import AdminFollowups from "./pages/admin/AdminFollowups";
import AdminEvidence from "./pages/admin/AdminEvidence";
import AdminAIMonitoring from "./pages/admin/AdminAIMonitoring";
import AdminHotspots from "./pages/admin/AdminHotspots";
import AdminPolicies from "./pages/admin/AdminPolicies";
import AdminAnalytics from "./pages/admin/AdminAnalytics";
import AdminAuditLogs from "./pages/admin/AdminAuditLogs";
import AdminNotifications from "./pages/admin/AdminNotifications";
import AdminProfile from "./pages/admin/AdminProfile";

function Landing() {
  const { t } = useLanguage();
  const [menuOpen, setMenuOpen] = useState(false);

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
          <Link to="/administration" onClick={() => setMenuOpen(false)}>{t("administration")}</Link>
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
          <div className="citizen-access">
            <div className="access-icon"><Users size={24} /></div>
            <div className="access-copy">
              <span className="access-kicker">CITIZEN SERVICES</span>
              <h2>{t("citizenPortal")}</h2>
              <p>{t("citizenDescription")}</p>
            </div>
            <div className="access-actions">
              <Link to="/login/citizen" className="access-login">{t("signIn")} <ArrowRight size={17} /></Link>
              <Link to="/signup/citizen" className="access-signup">{t("createAccount")}</Link>
            </div>
          </div>
        </div>
        <div className="hero-location"><MapPin size={15} /> Nanded, Maharashtra</div>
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
  const navigate = useNavigate();
  const { refreshUser } = useAuth();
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
        throw new Error(t("authAccountInactive"));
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
        throw new Error(t("authPortalDenied"));
      }

      if (role === "citizen") {
        navigate("/citizen/dashboard", { replace: true });
        return;
      }
      if (role === "officer") {
        await refreshUser();
        navigate("/officer/dashboard", { replace: true });
        return;
      }
      if (role === "supervisor") {
        await refreshUser();
        navigate("/supervisor/dashboard", { replace: true });
        return;
      }
      if (role === "admin") {
        await refreshUser();
        navigate("/admin/dashboard", { replace: true });
        return;
      }
      setAuthSuccess(t("authSuccess"));
    } catch (error) {
      setAuthError(
        error instanceof Error
          ? error.message
          : t("authGenericError")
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
              <button type="button" className="password-toggle" onClick={() => setShowPassword(!showPassword)} aria-label={showPassword ? t("hidePassword") : t("showPassword")}>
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
              {loading ? t("pleaseWait") : t(config.button)} <ChevronRight size={18} />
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
        <Route
          path="/citizen/dashboard"
          element={
            <CitizenProtectedRoute>
              <CitizenDashboard />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/submit"
          element={
            <CitizenProtectedRoute>
              <SubmitGrievance />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/grievances"
          element={
            <CitizenProtectedRoute>
              <MyGrievances />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/grievance/:id"
          element={
            <CitizenProtectedRoute>
              <CitizenGrievanceDetails />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/track"
          element={
            <CitizenProtectedRoute>
              <TrackGrievance />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/profile"
          element={
            <CitizenProtectedRoute>
              <CitizenProfile />
            </CitizenProtectedRoute>
          }
        />
        <Route
          path="/citizen/help"
          element={
            <CitizenProtectedRoute>
              <HelpSupport />
            </CitizenProtectedRoute>
          }
        />
        <Route path="/administration" element={<Administration />} />
        <Route path="/login/officer" element={<Login role="officer" />} />
                        <Route element={<OfficerProtectedRoute />}>
          <Route path="/officer/dashboard" element={<OfficerPageShell><OfficerDashboard /></OfficerPageShell>} />
          <Route path="/officer/queue" element={<OfficerPageShell><DepartmentQueue /></OfficerPageShell>} />
          <Route path="/officer/assigned" element={<OfficerPageShell><AssignedToMe /></OfficerPageShell>} />
          <Route path="/officer/escalations" element={<OfficerPageShell><Escalations /></OfficerPageShell>} />
          <Route path="/officer/reports" element={<OfficerPageShell><ReportsAnalytics /></OfficerPageShell>} />
          <Route path="/officer/profile" element={<OfficerPageShell><MyProfile /></OfficerPageShell>} />
          <Route path="/officer/notifications" element={<OfficerPageShell><Notifications /></OfficerPageShell>} />
          <Route path="/officer/grievances/:id" element={<OfficerPageShell><OfficerGrievanceDetails /></OfficerPageShell>} />
          <Route path="/officer/grievances/:id/update" element={<OfficerPageShell><UpdateGrievance /></OfficerPageShell>} />
        </Route>
        <Route path="/login/supervisor" element={<Login role="supervisor" />} />
        <Route element={<SupervisorProtectedRoute />}>
          <Route element={<SupervisorPageShell />}>
            <Route path="/supervisor/dashboard" element={<SupervisorDashboard />} />
            <Route path="/supervisor/department" element={<DepartmentOverview />} />
            <Route path="/supervisor/grievances" element={<GrievanceMonitoring />} />
            <Route path="/supervisor/officers" element={<OfficerManagement />} />
            <Route path="/supervisor/assignments" element={<AssignmentReassignment />} />
            <Route path="/supervisor/escalations" element={<EscalationManagement />} />
            <Route path="/supervisor/reports" element={<SupervisorReports />} />
            <Route path="/supervisor/notifications" element={<SupervisorNotifications />} />
            <Route path="/supervisor/profile" element={<SupervisorProfile />} />
          </Route>
        </Route>
        <Route path="/login/admin" element={<Login role="admin" />} />
        <Route element={<AdminProtectedRoute />}>
          <Route element={<AdminPageShell />}>
            <Route path="/admin/dashboard" element={<AdminDashboard />} />
            <Route path="/admin/grievances" element={<AdminGrievances />} />
            <Route path="/admin/grievances/:grievanceId" element={<AdminGrievanceDetail />} />
            <Route path="/admin/staff" element={<AdminStaffManagement />} />
            <Route path="/admin/departments" element={<AdminDepartments />} />
            <Route path="/admin/assignments" element={<AdminAssignments />} />
            <Route path="/admin/escalations" element={<AdminEscalations />} />
            <Route path="/admin/tasks" element={<AdminTasks />} />
            <Route path="/admin/followups" element={<AdminFollowups />} />
            <Route path="/admin/evidence" element={<AdminEvidence />} />
            <Route path="/admin/ai-monitoring" element={<AdminAIMonitoring />} />
            <Route path="/admin/hotspots" element={<AdminHotspots />} />
            <Route path="/admin/policies" element={<AdminPolicies />} />
            <Route path="/admin/analytics" element={<AdminAnalytics />} />
            <Route path="/admin/audit-logs" element={<AdminAuditLogs />} />
            <Route path="/admin/notifications" element={<AdminNotifications />} />
            <Route path="/admin/profile" element={<AdminProfile />} />
          </Route>
        </Route>
        <Route path="*" element={<Landing />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;
