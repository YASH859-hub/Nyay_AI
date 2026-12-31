import { useEffect, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import {
  LayoutDashboard,
  FileText,
  ClipboardList,
  ShieldCheck,
  LogOut,
  Building2,
  ChevronRight,
  AlertTriangle,
  BarChart3,
  UserRound,
  Bell,
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import { useLanguage } from "../../i18n/LanguageContext";
import LanguageSwitcher from "../../i18n/LanguageSwitcher";
import {
  STAFF_NOTIFICATION_UNREAD_EVENT,
  staffNotificationApi,
  type StaffNotificationUnreadEventDetail,
} from "../../api/staff-notifications";
import "./officer-page-shell.css";

export default function OfficerPageShell({
  children,
}: {
  children: React.ReactNode;
}) {
  const { user, signOut } = useAuth();
  const { t } = useLanguage();
  const navigate = useNavigate();
  const location = useLocation();
  const [unreadCount, setUnreadCount] = useState(0);
  const [unreadCountError, setUnreadCountError] = useState(false);
  const [signOutError, setSignOutError] = useState("");

  useEffect(() => {
    const handleUnreadUpdate = (event: Event) => {
      const detail = (event as CustomEvent<StaffNotificationUnreadEventDetail>).detail;
      if (typeof detail?.unread_count === "number") {
        setUnreadCount(detail.unread_count);
        setUnreadCountError(false);
      }
    };

    window.addEventListener(STAFF_NOTIFICATION_UNREAD_EVENT, handleUnreadUpdate);
    return () => {
      window.removeEventListener(STAFF_NOTIFICATION_UNREAD_EVENT, handleUnreadUpdate);
    };
  }, []);

  useEffect(() => {
    if (location.pathname === "/officer/notifications") return;

    let active = true;
    void staffNotificationApi.getUnreadCount()
      .then((response) => {
        if (active) {
          setUnreadCount(response.unread_count);
          setUnreadCountError(false);
        }
      })
      .catch(() => {
        if (active) setUnreadCountError(true);
      });

    return () => {
      active = false;
    };
  }, [location.pathname]);

  async function handleSignOut() {
    setSignOutError("");
    try {
      await signOut();
      navigate("/login/officer", { replace: true });
    } catch {
      setSignOutError(t("signOutError"));
    }
  }

  const departmentCount = user?.department_memberships.length ?? 0;
  const officerName = user?.display_name?.trim() || t("departmentOfficer");
  const initials = officerName
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part.charAt(0).toUpperCase())
    .join("");

  return (
    <div className="officer-shell">
      <header className="officer-global-header">
        <div className="officer-header-brand">
          <div className="officer-header-brand-mark">
            <ShieldCheck size={25} strokeWidth={2.1} />
          </div>

          <div className="officer-header-brand-copy">
            <div className="officer-header-brand-title">Nyay Saathi</div>
            <div className="officer-header-brand-subtitle">
            {t("officerPortalSubtitle")}
            </div>
          </div>
        </div>

        <div className="officer-header-context">
          <Building2 size={15} />
          <span>{t("governmentOfMaharashtra")}</span>
          <span className="officer-header-context-divider">/</span>
          <span>{t("districtAdministration")}</span>
        </div>

        <LanguageSwitcher />
        <NavLink
          to="/officer/profile"
          className="officer-header-identity"
          aria-label={t("myProfile")}
        >
          <div className="officer-header-avatar">{initials || "O"}</div>
          <div className="officer-header-identity-copy">
            <strong>{officerName}</strong>
            <span>{t("departmentOfficer")}</span>
          </div>
        </NavLink>
      </header>

      <div className="officer-layout">
        <aside className="officer-sidebar">
          <div className="officer-sidebar-divider" />
          <div className="officer-nav-label">{t("workspaceLabel")}</div>

          <nav className="officer-navigation" aria-label={t("officerPortal")}>
            <NavLink
              to="/officer/dashboard"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <LayoutDashboard size={18} />
              <span>{t("dashboard")}</span>
              <ChevronRight size={15} className="officer-nav-chevron" />
            </NavLink>

            <NavLink
              to="/officer/queue"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <FileText size={18} />
              <span>{t("departmentQueue")}</span>
            </NavLink>

            <NavLink
              to="/officer/assigned"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <ClipboardList size={18} />
              <span>{t("assignedToMe")}</span>
            </NavLink>
            <NavLink
              to="/officer/escalations"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <AlertTriangle size={18} />
              <span>{t("escalations")}</span>
            </NavLink>
            <NavLink
              to="/officer/reports"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <BarChart3 size={18} />
              <span>{t("reportsAnalytics")}</span>
            </NavLink>
            <NavLink
              to="/officer/profile"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <UserRound size={18} />
              <span>{t("myProfile")}</span>
            </NavLink>
            <NavLink
              to="/officer/notifications"
              aria-label={unreadCountError
                ? `${t("notifications")}, ${t("unreadCountUnavailable")}`
                : t("notificationsUnread").replace("{count}", String(unreadCount))}
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <Bell size={18} />
              <span>{t("notifications")}</span>
              {unreadCountError ? (
                <span className="officer-nav-badge" title={t("unreadCountUnavailable")}>!</span>
              ) : unreadCount > 0 && (
                <span className="officer-nav-badge">{unreadCount}</span>
              )}
            </NavLink>
          </nav>

          <div className="officer-sidebar-bottom">
            <div className="officer-access-card">
              <Building2 size={17} />
              <div>
                <strong>{t("departmentAccess")}</strong>
                <span>
                  {t("authorizedDepartments").replace("{count}", String(departmentCount))}
                </span>
              </div>
            </div>

            <div className="officer-profile">
              <div className="officer-avatar">{initials || "O"}</div>
              <div className="officer-profile-info">
                <strong>{officerName}</strong>
                <span>{t("departmentOfficer")}</span>
              </div>
            </div>

            <button
              className="officer-signout"
              type="button"
              onClick={handleSignOut}
            >
              <LogOut size={17} />
              <span>{t("signOut")}</span>
            </button>
          </div>
        </aside>

        <main className="officer-main">
          <div className="officer-main-content">
            {signOutError && <div className="officer-shell-error" role="alert">{signOutError}</div>}
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}








