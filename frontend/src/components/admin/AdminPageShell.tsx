import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bell,
  Building2,
  ChevronDown,
  ChevronUp,
  FileSearch,
  FileText,
  Flame,
  GitBranch,
  History,
  LayoutDashboard,
  LogOut,
  Menu,
  MessageSquareMore,
  ShieldCheck,
  SlidersHorizontal,
  UserCheck,
  UserRound,
  Users,
  X,
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import "./admin-page-shell.css";

type NavGroup = {
  id: string;
  label: string;
  items: Array<{
    to: string;
    label: string;
    icon: React.ComponentType<{ size?: number }>;
  }>;
};

const NAV_GROUPS: NavGroup[] = [
  {
    id: "workspace",
    label: "WORKSPACE",
    items: [
      { to: "/admin/dashboard", label: "Dashboard", icon: LayoutDashboard },
      { to: "/admin/grievances", label: "All Grievances", icon: FileText },
      { to: "/admin/staff", label: "Staff Management", icon: Users },
      { to: "/admin/departments", label: "Departments", icon: Building2 },
      { to: "/admin/assignments", label: "Assignments", icon: UserCheck },
    ],
  },
  {
    id: "operations",
    label: "OPERATIONS",
    items: [
      { to: "/admin/escalations", label: "Escalations & SLA", icon: AlertTriangle },
      { to: "/admin/tasks", label: "Interdepartmental Tasks", icon: GitBranch },
      { to: "/admin/followups", label: "Citizen Follow-ups", icon: MessageSquareMore },
      { to: "/admin/evidence", label: "Evidence Review", icon: FileSearch },
    ],
  },
  {
    id: "intelligence",
    label: "INTELLIGENCE",
    items: [
      { to: "/admin/ai-monitoring", label: "AI Monitoring", icon: Activity },
      { to: "/admin/hotspots", label: "Recurring Hotspots", icon: Flame },
      { to: "/admin/policies", label: "Policy Management", icon: SlidersHorizontal },
      { to: "/admin/analytics", label: "Reports & Analytics", icon: BarChart3 },
    ],
  },
  {
    id: "system",
    label: "SYSTEM",
    items: [
      { to: "/admin/audit-logs", label: "Audit Logs", icon: History },
      { to: "/admin/notifications", label: "Notifications", icon: Bell },
      { to: "/admin/profile", label: "My Profile", icon: UserRound },
    ],
  },
];

export default function AdminPageShell() {
  const { user, signOut } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const prevUserIdRef = useRef<string | null>(user?.user_id ?? null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const menuRef = useRef<HTMLDivElement | null>(null);

  // INTEGRATION-07: Clear cached administrative queries whenever the authenticated user changes.
  useEffect(() => {
    const currentId = user?.user_id ?? null;
    if (prevUserIdRef.current !== currentId) {
      queryClient.removeQueries({ queryKey: ["admin"] });
      prevUserIdRef.current = currentId;
    }
  }, [user?.user_id, queryClient]);

  useEffect(() => {
    if (!menuOpen) return;
    function onDocClick(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  async function handleSignOut() {
    try {
      queryClient.removeQueries({ queryKey: ["admin"] });
      await signOut();
      navigate("/login/admin", { replace: true });
    } catch {
      // Keep active session if sign-out fails.
    }
  }

  const adminName = user?.display_name?.trim() || "Administrator";
  const initials = adminName
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part.charAt(0).toUpperCase())
    .join("");

  return (
    <div className="admin-shell">
      <header className="admin-global-header">
        <div className="admin-header-brand">
          <button
            type="button"
            className="admin-mobile-toggle"
            aria-label={mobileOpen ? "Close menu" : "Open menu"}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((prev) => !prev)}
          >
            {mobileOpen ? <X size={19} /> : <Menu size={19} />}
          </button>
          <div className="admin-header-brand-mark">
            <ShieldCheck size={22} strokeWidth={2.2} />
          </div>
          <div className="admin-header-brand-copy">
            <span className="admin-header-brand-title">Nyay Saathi</span>
            <span className="admin-header-brand-subtitle">
              Admin Portal &bull; District Grievance Management
            </span>
          </div>
        </div>

        <div className="admin-header-right">
          <NavLink
            to="/admin/notifications"
            className="admin-header-bell"
            aria-label="Notifications"
            title="Notifications"
          >
            <Bell size={17} />
          </NavLink>

          <div className="admin-identity-wrap" ref={menuRef}>
            <button
              type="button"
              className="admin-identity-btn"
              aria-expanded={menuOpen}
              aria-haspopup="menu"
              onClick={() => setMenuOpen((prev) => !prev)}
            >
              <span className="admin-avatar">{initials || "A"}</span>
              <span className="admin-identity-copy">
                <strong>{adminName}</strong>
                <span>District Administrator</span>
              </span>
              <ChevronDown size={14} />
            </button>

            {menuOpen && (
              <div className="admin-profile-menu" role="menu">
                <NavLink
                  to="/admin/profile"
                  role="menuitem"
                  onClick={() => setMenuOpen(false)}
                >
                  <UserRound size={15} /> My Profile
                </NavLink>
                <NavLink
                  to="/admin/audit-logs"
                  role="menuitem"
                  onClick={() => setMenuOpen(false)}
                >
                  <History size={15} /> Audit Logs
                </NavLink>
                <button
                  type="button"
                  role="menuitem"
                  className="danger"
                  onClick={() => void handleSignOut()}
                >
                  <LogOut size={15} /> Sign Out
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      <div className="admin-layout">
        <div
          className={`admin-backdrop ${mobileOpen ? "open" : ""}`}
          onClick={() => setMobileOpen(false)}
          aria-hidden="true"
        />

        <aside
          className={`admin-sidebar ${mobileOpen ? "open" : ""}`}
          aria-label="Admin navigation"
        >
          {NAV_GROUPS.map((group) => {
            const isCollapsed = Boolean(collapsed[group.id]);
            return (
              <div className="admin-nav-group" key={group.id}>
                <button
                  type="button"
                  className="admin-nav-group-btn"
                  aria-expanded={!isCollapsed}
                  onClick={() =>
                    setCollapsed((prev) => ({
                      ...prev,
                      [group.id]: !prev[group.id],
                    }))
                  }
                >
                  <span>{group.label}</span>
                  {isCollapsed ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
                </button>
                {!isCollapsed && (
                  <div className="admin-nav-group-links">
                    {group.items.map((item) => {
                      const Icon = item.icon;
                      return (
                        <NavLink
                          key={item.to}
                          to={item.to}
                          onClick={() => setMobileOpen(false)}
                          className={({ isActive }) =>
                            `admin-nav-link ${isActive ? "active" : ""}`
                          }
                        >
                          <Icon size={16} />
                          <span>{item.label}</span>
                        </NavLink>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}

          <div className="admin-sidebar-footer">
            <div className="admin-access-box">
              <ShieldCheck size={17} />
              <div>
                <strong>Admin Access</strong>
                <span>Nanded District Governance</span>
              </div>
            </div>
            <button
              type="button"
              className="admin-signout-btn"
              onClick={() => void handleSignOut()}
            >
              <LogOut size={15} />
              <span>Sign out</span>
            </button>
          </div>
        </aside>

        <main className="admin-main">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
