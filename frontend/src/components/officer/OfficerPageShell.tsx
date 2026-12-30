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
  const navigate = useNavigate();
  const location = useLocation();
  const [unreadCount, setUnreadCount] = useState(0);

  useEffect(() => {
    const handleUnreadUpdate = (event: Event) => {
      const detail = (event as CustomEvent<StaffNotificationUnreadEventDetail>).detail;
      if (typeof detail?.unread_count === "number") {
        setUnreadCount(detail.unread_count);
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
        if (active) setUnreadCount(response.unread_count);
      })
      .catch(() => {
        if (active) setUnreadCount(0);
      });

    return () => {
      active = false;
    };
  }, [location.pathname]);

  async function handleSignOut() {
    try {
      await signOut();
      navigate("/login/officer", { replace: true });
    } catch {
      // Preserve the current session if sign-out fails.
    }
  }

  const departmentCount = user?.department_memberships.length ?? 0;
  const officerName = user?.display_name?.trim() || "Officer";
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
              Officer Portal • District Grievance Management
            </div>
          </div>
        </div>

        <div className="officer-header-context">
          <Building2 size={15} />
          <span>Government of Maharashtra</span>
          <span className="officer-header-context-divider">/</span>
          <span>District Administration</span>
        </div>

        <div className="officer-header-identity">
          <div className="officer-header-avatar">{initials || "O"}</div>
          <div className="officer-header-identity-copy">
            <strong>{officerName}</strong>
            <span>Department Officer</span>
          </div>
        </div>
      </header>

      <div className="officer-layout">
        <aside className="officer-sidebar">
          <div className="officer-sidebar-divider" />
          <div className="officer-nav-label">WORKSPACE</div>

          <nav className="officer-navigation" aria-label="Officer navigation">
            <NavLink
              to="/officer/dashboard"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <LayoutDashboard size={18} />
              <span>Dashboard</span>
              <ChevronRight size={15} className="officer-nav-chevron" />
            </NavLink>

            <NavLink
              to="/officer/queue"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <FileText size={18} />
              <span>Department Queue</span>
            </NavLink>

            <NavLink
              to="/officer/assigned"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <ClipboardList size={18} />
              <span>Assigned to Me</span>
            </NavLink>
            <NavLink
              to="/officer/escalations"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <AlertTriangle size={18} />
              <span>Escalations</span>
            </NavLink>
            <NavLink
              to="/officer/reports"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <BarChart3 size={18} />
              <span>Reports & Analytics</span>
            </NavLink>
            <NavLink
              to="/officer/profile"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <UserRound size={18} />
              <span>My Profile</span>
            </NavLink>
            <NavLink
              to="/officer/notifications"
              className={({ isActive }) =>
                `officer-nav-link ${isActive ? "active" : ""}`
              }
            >
              <Bell size={18} />
              <span>Notifications</span>
              {unreadCount > 0 && (
                <span className="officer-nav-badge">{unreadCount}</span>
              )}
            </NavLink>
          </nav>

          <div className="officer-sidebar-bottom">
            <div className="officer-access-card">
              <Building2 size={17} />
              <div>
                <strong>Department access</strong>
                <span>
                  {departmentCount} authorised{" "}
                  {departmentCount === 1 ? "department" : "departments"}
                </span>
              </div>
            </div>

            <div className="officer-profile">
              <div className="officer-avatar">{initials || "O"}</div>
              <div className="officer-profile-info">
                <strong>{officerName}</strong>
                <span>Department Officer</span>
              </div>
            </div>

            <button
              className="officer-signout"
              type="button"
              onClick={handleSignOut}
            >
              <LogOut size={17} />
              <span>Sign out</span>
            </button>
          </div>
        </aside>

        <main className="officer-main">
          <div className="officer-main-content">{children}</div>
        </main>
      </div>
    </div>
  );
}








