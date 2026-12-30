import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  AlertTriangle, BarChart3, Bell, Building2, ChevronRight,
  FileText, LayoutDashboard, LogOut, Menu, ShieldCheck, UserRound, Users, X,
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import { SupervisorDepartmentContext } from "../../auth/SupervisorDepartmentContext";
import {
  STAFF_NOTIFICATION_UNREAD_EVENT,
  staffNotificationApi,
  type StaffNotificationUnreadEventDetail,
} from "../../api/staff-notifications";
import "./supervisor-page-shell.css";

export default function SupervisorPageShell() {
  const { user, signOut } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [unreadCount, setUnreadCount] = useState(0);
  const [unreadCountError, setUnreadCountError] = useState(false);
  const [notificationCountFresh, setNotificationCountFresh] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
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
    try {
      await signOut();
      navigate("/login/supervisor", { replace: true });
    } catch {
      // Keep the current session if sign-out fails.
    }
  }

  const name = user?.display_name?.trim() || "Supervisor";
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
            <span>Supervisor Portal</span>
          </div>
          <button className="supervisor-mobile-menu" type="button" aria-label={mobileNavOpen ? "Close navigation" : "Open navigation"} aria-expanded={mobileNavOpen} onClick={() => setMobileNavOpen((open) => !open)}>
            {mobileNavOpen ? <X size={20} /> : <Menu size={20} />}
          </button>
        </div>
        <div className="supervisor-header-context">
          <Building2 size={15} />
          <span>Government of Maharashtra</span>
          <b>/</b>
          <span>District Administration</span>
          {departments.length > 1 ? (
            <select
              className="supervisor-department-select"
              aria-label="Select authorised department"
              value={departmentId}
              onChange={(event) => setSelectedDepartmentId(event.target.value)}
            >
              {departments.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
          ) : departmentId ? <span>{departmentId}</span> : null}
        </div>
        <div className="supervisor-header-identity">
          <div className="supervisor-header-avatar">{initials}</div>
          <div><strong>{name}</strong><span>Department Supervisor</span></div>
        </div>
      </header>

      <div className="supervisor-layout">
        <aside className={`supervisor-sidebar ${mobileNavOpen ? "mobile-open" : ""}`}>
          <div className="supervisor-nav-label">WORKSPACE</div>
          <nav className="supervisor-navigation" aria-label="Supervisor navigation">
            <NavLink to="/supervisor/dashboard" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><LayoutDashboard size={18} /><span>Dashboard</span><ChevronRight size={15} /></NavLink>
            <NavLink to="/supervisor/department" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Building2 size={18} /><span>Department Overview</span></NavLink>
            <NavLink to="/supervisor/grievances" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><FileText size={18} /><span>Grievance Monitoring</span></NavLink>
            <NavLink to="/supervisor/officers" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Users size={18} /><span>Officer Management</span></NavLink>
            <NavLink to="/supervisor/assignments" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><UserRound size={18} /><span>Assignments</span></NavLink>
            <NavLink to="/supervisor/escalations" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><AlertTriangle size={18} /><span>Escalations</span></NavLink>
            <NavLink to="/supervisor/reports" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><BarChart3 size={18} /><span>Reports &amp; Analytics</span></NavLink>
            <NavLink to="/supervisor/profile" onClick={() => setMobileNavOpen(false)} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><UserRound size={18} /><span>My Profile</span></NavLink>
            <NavLink to="/supervisor/notifications" onClick={() => setMobileNavOpen(false)} aria-label={unreadCountUnavailable ? "Notifications, unread count unavailable" : `Notifications, ${unreadCount} unread`} className={({ isActive }) => `supervisor-nav-link ${isActive ? "active" : ""}`}><Bell size={18} /><span>Notifications</span>{unreadCountUnavailable ? <b title="Unread count unavailable">!</b> : unreadCount > 0 && <b>{unreadCount}</b>}</NavLink>
          </nav>

          <div className="supervisor-sidebar-bottom">
            <div className="supervisor-access-card"><Building2 size={17} /><div><strong>Supervisor access</strong><span>{departments.length} authorised {departments.length === 1 ? "department" : "departments"}</span></div></div>
            <button className="supervisor-signout" type="button" onClick={handleSignOut}><LogOut size={17} /><span>Sign out</span></button>
          </div>
        </aside>
        <main className="supervisor-main"><div className="supervisor-main-content"><Outlet /></div></main>
      </div>
    </div>
    </SupervisorDepartmentContext.Provider>
  );
}
