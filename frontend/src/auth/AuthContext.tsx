import {
    createContext,
    useContext,
    useEffect,
    useState,
    type ReactNode,
} from "react";
import type { Session } from "@supabase/supabase-js";
import { getCurrentUser, type CurrentUser } from "../api/auth";
import { getSupabase, signOut as supabaseSignOut } from "../api/supabase";
import { clearCitizenPermissionsCache } from "../utils/citizenPermissions";

interface AuthContextValue {
    user: CurrentUser | null;
    session: Session | null;
    loading: boolean;
    refreshUser: () => Promise<void>;
    signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<CurrentUser | null>(null);
    const [session, setSession] = useState<Session | null>(null);
    const [loading, setLoading] = useState(true);

    async function loadUser() {
        const currentUser = await getCurrentUser();

        if (!currentUser.is_active) {
            throw new Error("Account is inactive.");
        }

        setUser(currentUser);
    }

    async function refreshUser() {
        await loadUser();
    }

    async function signOut() {
        await supabaseSignOut();
        clearCitizenPermissionsCache();
        setUser(null);
        setSession(null);
    }

    useEffect(() => {
        let mounted = true;

        const supabase = getSupabase();

        async function initialize() {
            try {
                const { data } = await supabase.auth.getSession();

                if (!mounted) return;

                setSession(data.session);

                if (data.session) {
                    await loadUser();
                }
            } catch {
                if (mounted) {
                    setUser(null);
                    setSession(null);
                }
            } finally {
                if (mounted) setLoading(false);
            }
        }

        void initialize();

        const {
            data: { subscription },
        } = supabase.auth.onAuthStateChange((event, nextSession) => {
            setSession(nextSession);

            if (!nextSession || event === "SIGNED_OUT") {
                setUser(null);
                setLoading(false);
                return;
            }

            // Avoid blanking an already-loaded workspace on background token refresh.
            if (event !== "TOKEN_REFRESHED") {
                setLoading(true);
            }

            queueMicrotask(() => {
                if (mounted) {
                    void loadUser()
                        .catch((err) => {
                            const status = (err as { response?: { status?: number } })?.response?.status;
                            if (status === 401 || status === 403) {
                                setUser(null);
                            }
                        })
                        .finally(() => {
                            if (mounted) setLoading(false);
                        });
                }
            });
        });

        return () => {
            mounted = false;
            subscription.unsubscribe();
        };
    }, []);

    return (
        <AuthContext.Provider
            value={{ user, session, loading, refreshUser, signOut }}
        >
            {children}
        </AuthContext.Provider>
    );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
    const context = useContext(AuthContext);

    if (!context) {
        throw new Error("useAuth must be used within AuthProvider.");
    }

    return context;
}