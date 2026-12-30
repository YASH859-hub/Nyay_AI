import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "./AuthContext";

export default function AdminProtectedRoute() {
  const { user, loading, session } = useAuth();

  if (loading) {
    return (
      <div
        style={{
          minHeight: "100vh",
          display: "grid",
          placeItems: "center",
          background: "#f5f7fb",
          color: "#002046",
          fontWeight: 600,
          fontSize: 14,
        }}
      >
        Loading secure administration workspace...
      </div>
    );
  }

  if (!session || !user) {
    return <Navigate to="/login/admin" replace />;
  }

  const isActiveAdmin = user.platform_role === "ADMIN" && user.is_active;
  if (!isActiveAdmin) {
    return <Navigate to="/" replace />;
  }

  return <Outlet />;
}
