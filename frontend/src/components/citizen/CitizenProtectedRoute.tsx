import { useEffect, useState, type ReactNode } from "react";
import { Navigate } from "react-router-dom";
import { getCurrentUser } from "../../api/auth";
import { getSupabase, isSupabaseConfigured, signOut } from "../../api/supabase";
import { useLanguage } from "../../i18n/LanguageContext";
import { requestCitizenDevicePermissions } from "../../utils/citizenPermissions";
import StateNotice from "./StateNotice";
import "../../citizen-pages.css";

type AuthStatus = "checking" | "authorized" | "unauthenticated" | "error";

type CitizenProtectedRouteProps = {
  children: ReactNode;
};

export default function CitizenProtectedRoute({
  children,
}: CitizenProtectedRouteProps) {
  const { language, t } = useLanguage();
  const configured = isSupabaseConfigured();
  const isLocalDevPreview = !configured && import.meta.env.DEV;
  const [status, setStatus] = useState<AuthStatus>(() =>
    configured ? "checking" : isLocalDevPreview ? "authorized" : "unauthenticated",
  );
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (status === "authorized") {
      void requestCitizenDevicePermissions(language);
    }
  }, [status, language]);

  useEffect(() => {
    if (!configured) return;
    let active = true;

    getSupabase()
      .auth.getSession()
      .then(async ({ data: { session }, error: sessionError }) => {
        if (sessionError) throw sessionError;
        if (!session?.access_token) {
          if (active) setStatus("unauthenticated");
          return;
        }

        const user = await getCurrentUser();
        if (!user.is_active || user.platform_role !== "CITIZEN") {
          await signOut().catch(() => undefined);
          if (active) setStatus("unauthenticated");
          return;
        }

        if (active) setStatus("authorized");
      })
      .catch(() => {
        if (active) setStatus("error");
      });

    return () => {
      active = false;
    };
  }, [configured, attempt]);

  if (isLocalDevPreview) {
    return (
      <>
        <div className="citizen-dev-banner">
          <StateNotice variant="dev-preview" message={t("devPreviewBanner")} />
        </div>
        {children}
      </>
    );
  }

  if (status === "checking") {
    return (
      <div className="citizen-auth-screen">
        <StateNotice variant="loading" message={t("checkingSession")} />
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="citizen-auth-screen">
        <StateNotice
          variant="error"
          message={t("sessionCheckFailed")}
          actionLabel={t("retry")}
          onAction={() => {
            setStatus("checking");
            setAttempt((value) => value + 1);
          }}
        />
      </div>
    );
  }

  if (status === "unauthenticated") {
    return <Navigate to="/login/citizen" replace />;
  }

  return <>{children}</>;
}
