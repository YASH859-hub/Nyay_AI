import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "./AuthContext";

export default function SupervisorProtectedRoute() {
  const { user, loading, session } = useAuth();

  if (loading) return <div className="supervisor-loading">Loading secure workspace...</div>;
  if (!session || !user) return <Navigate to="/login/supervisor" replace />;

  const hasSupervisorAccess =
    user.platform_role === "STAFF" &&
    user.is_active &&
    user.department_memberships.some(
      (membership) => membership.department_role === "SUPERVISOR",
    );

  if (!hasSupervisorAccess) return <Navigate to="/" replace />;

  return <Outlet />;
}
