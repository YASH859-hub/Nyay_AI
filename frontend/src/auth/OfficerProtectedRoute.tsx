import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "./AuthContext";

export default function OfficerProtectedRoute() {
    const { user, loading, session } = useAuth();

    if (loading) {
        return <div>Loading...</div>;
    }

    if (!session || !user) {
        return <Navigate to="/login/officer" replace />;
    }

    const hasOfficerAccess =
        user.platform_role === "STAFF" &&
        user.is_active &&
        user.department_memberships.some(
            (membership) => membership.department_role === "OFFICER"
        );

    if (!hasOfficerAccess) {
        return <Navigate to="/" replace />;
    }

    return <Outlet />;
}