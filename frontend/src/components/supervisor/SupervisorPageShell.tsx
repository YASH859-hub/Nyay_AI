import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  AlertTriangle, BarChart3, Bell, Building2, ChevronRight,
  FileText, LayoutDashboard, LogOut, Menu, ShieldCheck, UserRound, Users, X,
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import { SupervisorDepartmentContext } from "../../auth/SupervisorDepartmentContext";
import { useLanguage } from "../../i18n/LanguageContext";
import LanguageSwitcher from "../../i18n/LanguageSwitcher";
import {
  STAFF_NOTIFICATION_UNREAD_EVENT,
  staffNotificationApi,
  type StaffNotificationUnreadEventDetail,
} from "../../api/staff-notifications";
import "./supervisor-page-shell.css";

export default function SupervisorPageShell() {
  const { user, signOut } = useAuth();
  const { t } = useLanguage();
  const navigate = useNavigate();
  const location = useLocation();
  const [unreadCount, setUnreadCount] = useState(0);
  const [unreadCountError, setUnreadCountError] = useState(false);
  const [notificationCountFresh, setNotificationCountFresh] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [signOutError, setSignOutError] = useState("");
  const departments = user?.department_memberships
    .filter((item) => item.department_role === "SUPERVISOR")
    .map((membership) => membership.department_id) ?? [];
  const [selectedDepartmentId, setSelectedDepartmentId] = useState(departments[0] ?? "");
  const departmentId = departments.includes(selectedDepartmentId)
    ? selectedDepartmentId
    : departments[0] ?? "";

  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<StaffNotificationUnreadEventDetail>).detail;
      if (typeof detail?.unread_count === "number") {
        setUnreadCount(detail.unread_count);
        setUnreadCountError(false);
        setNotificationCountFresh(true);
      }
    };
    window.addEventListener(STAFF_NOTIFICATION_UNREAD_EVENT, handler);
    return () => window.removeEventListener(STAFF_NOTIFICATION_UNREAD_EVENT, handler);
  }, []);

  useEffect(() => {
    if (location.pathname === "/supervisor/notifications") return;
    let active = true;
    void staffNotificationApi.getUnreadCount()
      .then((response) => {
        if (active) {
          setUnreadCount(response.unread_count);
          setUnreadCountError(false);
          setNotificationCountFresh(true);
        }
      })
      .catch(() => { if (active) setUnreadCountError(true); });
    return () => { active = false; };
  }, [location.pathname]);

  async function handleSignOut() {
    setSignOutError("");
    try {
      await signOut();
      navigate("/login/supervisor", { replace: true });
    } catch {
      setSignOutError(t("signOutError"));
    }
  }

  const name = user?.display_name?.trim() || t("departmentSupervisor");
  const initials = name.split(/\s+/).slice(0, 2).map((part) => part.charAt(0).toUpperCase()).join("");
  const unreadCountUnavailable = unreadCountError ||
    (location.pathname === "/supervisor/notifications" && !notificationCountFresh);
  return (
    <SupervisorDepartmentContext.Provider value={{ departmentId, setDepartmentId: setSelectedDepartmentId }}>
    <div className="supervisor-shell">
      <header className="supervisor-global-header">
        <div className="supervisor-header-brand">
          <div className="supervisor-header-brand-mark"><ShieldCheck size={25} /></div>
          <div>
            <strong>Nyay Saathi</strong>
            <span>{t("supervisorPortal")}</span>
          </div>
          <button className="supervisor-mobile-menu" type="button" aria-label={mobileNavOpen ? t("closeNavigation") : t("openNavigation")} aria-expanded={mobileNavOpen} onClick={() => setMobileNavOpen((open) => !open)}>
            {mobileNavOpen ? <X size={20} /> : <Menu size={20} />}
          </button>
        </div>
        <div className="supervisor-header-context">
          <Building2 size={15} />
          <span>{t("governmentOfMaharashtra")}</span>
          <b>/</b>
          <span>{t("districtAdministration")}</span>
          {departments.length > 1 ? (
            <select
              className="supervisor-department-select"
              aria-label={t("selectDepartment")}
              value={departmentId}
              onChange={(event) => setSelectedDepartmentId(event.target.value)}
            >
              {departments.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
          ) : departmentId ? <span>{departmentId}</span> : null}
        </div>
        <LanguageSwitcher />
        <Link to="/supervisor/profile" className="supervisor-header-identity" aria-label={t("myProfile")}>
          <div className="supervisor-header-avatar">{initials}</div>
          <div><strong>{name}</strong><span>{t("departmentSupervisor")}</span></div>
        </Link>
      </header>

      <div className="supervisor-layout">
        <aside className={`supervisor-sidebar ${mobileNavOpen ? "mobile-open" : ""}`}>
          <div className="supervisor-nav-label">{t("workspaceLabel")}</div>
          <nav className="supervisor-navigation" aria-label={t("supervisorPortal")}>
            <NavLink to="/supervisor/dashboard" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><LayoutDashboard size={18} /><span>{t("dashboard")}</span><ChevronRight size={15} /></NavLink>
            <NavLink to="/supervisor/department" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Building2 size={18} /><span>{t("departmentOverview")}</span></NavLink>
            <NavLink to="/supervisor/grievances" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><FileText size={18} /><span>{t("grievanceMonitoring")}</span></NavLink>
            <NavLink to="/supervisor/officers" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Users size={18} /><span>{t("officerManagement")}</span></NavLink>
            <NavLink to="/supervisor/assignments" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><UserRound size={18} /><span>{t("assignments")}</span></NavLink>
            <NavLink to="/supervisor/escalations" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><AlertTriangle size={18} /><span>{t("escalations")}</span></NavLink>
            <NavLink to="/supervisor/reports" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><BarChart3 size={18} /><span>{t("reportsAnalytics")}</span></NavLink>
            <NavLink to="/supervisor/profile" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><UserRound size={18} /><span>{t("myProfile")}</span></NavLink>
            <NavLink to="/supervisor/notifications" onClick={() => setMobileNavOpen(false)} aria-label={unreadCountUnavailable ? `${t("notifications")}, ${t("unreadCountUnavailable")}` : t("notificationsUnread").replace("{count}", String(unreadCount))} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Bell size={18} /><span>{t("notifications")}</span>{unreadCountUnavailable ? <b title={t("unreadCountUnavailable")}>!</b> : unreadCount > 0 && <b>{unreadCount}</b>}</NavLink>
          </nav>

          <div className="supervisor-sidebar-bottom">
            <div className="supervisor-access-card"><Building2 size={17} /><div><strong>{t("supervisorAccess")}</strong><span>{t("authorizedDepartments").replace("{count}", String(departments.length))}</span></div></div>
            <button className="supervisor-signout" type="button" onClick={handleSignOut}><LogOut size={17} /><span>{t("signOut")}</span></button>
          </div>
        </aside>
        <main className="supervisor-main"><div className="supervisor-main-content">
          {signOutError && <div className="supervisor-shell-error" role="alert">{signOutError}</div>}
          <Outlet />
        </div></main>
      </div>
    </div>
    </SupervisorDepartmentContext.Provider>
  );
}
