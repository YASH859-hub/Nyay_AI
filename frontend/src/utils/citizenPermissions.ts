import { citizenApi } from "../api/citizen";
import type { Language } from "../i18n/translations";

export type DevicePermissionState =
  | "idle"
  | "requesting"
  | "granted"
  | "denied"
  | "unavailable";

export type CachedCitizenLocation = {
  district: string;
  talukaName: string;
  locality: string;
  resolutionStatus: string;
  resolvedAt: string;
};

export type CitizenPermissionsSnapshot = {
  locationStatus: DevicePermissionState;
  cameraStatus: DevicePermissionState;
  locationMessage?: string;
  cachedLocation: CachedCitizenLocation | null;
  promptedThisSession: boolean;
};

const STORAGE_KEY = "nyay_citizen_device_permissions_v1";

const DEFAULT_SNAPSHOT: CitizenPermissionsSnapshot = {
  locationStatus: "idle",
  cameraStatus: "idle",
  cachedLocation: null,
  promptedThisSession: false,
};

type Listener = (snapshot: CitizenPermissionsSnapshot) => void;
const listeners = new Set<Listener>();
let inFlightRequest: Promise<CitizenPermissionsSnapshot> | null = null;

function readSnapshot(): CitizenPermissionsSnapshot {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SNAPSHOT };
    const parsed = JSON.parse(raw) as Partial<CitizenPermissionsSnapshot>;
    return {
      locationStatus: parsed.locationStatus ?? "idle",
      cameraStatus: parsed.cameraStatus ?? "idle",
      locationMessage: parsed.locationMessage,
      cachedLocation: parsed.cachedLocation ?? null,
      promptedThisSession: Boolean(parsed.promptedThisSession),
    };
  } catch {
    return { ...DEFAULT_SNAPSHOT };
  }
}

let currentSnapshot: CitizenPermissionsSnapshot = readSnapshot();

function updateSnapshot(patch: Partial<CitizenPermissionsSnapshot>): CitizenPermissionsSnapshot {
  currentSnapshot = { ...currentSnapshot, ...patch };
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(currentSnapshot));
  } catch {
    // Ignore storage quota errors in private browsing.
  }
  listeners.forEach((listener) => listener(currentSnapshot));
  return currentSnapshot;
}

export function getCitizenPermissionsSnapshot(): CitizenPermissionsSnapshot {
  return currentSnapshot;
}

export function subscribeCitizenPermissions(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function clearCitizenPermissionsCache(): void {
  currentSnapshot = { ...DEFAULT_SNAPSHOT };
  try {
    sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore storage errors.
  }
  listeners.forEach((listener) => listener(currentSnapshot));
}

async function requestCameraAccess(): Promise<DevicePermissionState> {
  if (!navigator.mediaDevices?.getUserMedia) {
    return "unavailable";
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true });
    // Immediately stop camera tracks after permission is granted so hardware LED turns off.
    stream.getTracks().forEach((track) => track.stop());
    return "granted";
  } catch (err) {
    const name = err instanceof Error ? err.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      return "denied";
    }
    return "unavailable";
  }
}

async function requestLocationAndResolve(
  locale: Language,
): Promise<{
  status: DevicePermissionState;
  cachedLocation: CachedCitizenLocation | null;
  message?: string;
}> {
  if (!navigator.geolocation) {
    return {
      status: "unavailable",
      cachedLocation: null,
      message: "Location services are unavailable in this browser.",
    };
  }

  return new Promise((resolve) => {
    navigator.geolocation.getCurrentPosition(
      (position) => {
        void citizenApi
          .resolveLocation({
            latitude: position.coords.latitude,
            longitude: position.coords.longitude,
            accuracy_meters:
              Number.isFinite(position.coords.accuracy) && position.coords.accuracy > 0
                ? position.coords.accuracy
                : null,
            locale,
            purpose: "grievance_intake",
          })
          .then((response) => {
            const res = response.data;
            if (res.taluka_valid && res.location.taluka_name) {
              resolve({
                status: "granted",
                cachedLocation: {
                  district: res.location.district || "Nanded",
                  talukaName: res.location.taluka_name,
                  locality: res.location.locality || "",
                  resolutionStatus: res.resolution_status,
                  resolvedAt: new Date().toISOString(),
                },
                message: `Detected Nanded taluka: ${res.location.taluka_name}.`,
              });
              return;
            }
            resolve({
              status: "granted",
              cachedLocation: null,
              message:
                res.resolution_status === "OUTSIDE_SERVICE_AREA"
                  ? "Detected location is outside Nanded District. You can pick your Nanded taluka in the form."
                  : res.resolution_status === "LOW_ACCURACY"
                    ? "GPS accuracy was low. You can retry or select your Nanded taluka."
                    : "Could not match a unique Nanded taluka automatically.",
            });
          })
          .catch(() => {
            resolve({
              status: "granted",
              cachedLocation: null,
              message: "Location permission granted, but automatic taluka lookup is currently unavailable.",
            });
          });
      },
      (geoError) => {
        resolve({
          status:
            geoError.code === geoError.PERMISSION_DENIED
              ? "denied"
              : "unavailable",
          cachedLocation: null,
          message:
            geoError.code === geoError.PERMISSION_DENIED
              ? "Location permission was denied. You can enable it anytime or enter your taluka manually."
              : "Could not detect your GPS location right now.",
        });
      },
      { enableHighAccuracy: false, timeout: 5_000, maximumAge: 300_000 },
    );
  });
}

/**
 * Request Location + Camera permissions once upon citizen login/portal entry,
 * or force a re-request when triggered explicitly by the user.
 */
export async function requestCitizenDevicePermissions(
  locale: Language,
  options?: { force?: boolean },
): Promise<CitizenPermissionsSnapshot> {
  const force = Boolean(options?.force);
  if (!force && currentSnapshot.promptedThisSession) {
    return currentSnapshot;
  }
  if (inFlightRequest) {
    return inFlightRequest;
  }

  inFlightRequest = (async () => {
    updateSnapshot({
      promptedThisSession: true,
      locationStatus:
        force || currentSnapshot.locationStatus === "idle"
          ? "requesting"
          : currentSnapshot.locationStatus,
      cameraStatus:
        force || currentSnapshot.cameraStatus === "idle"
          ? "requesting"
          : currentSnapshot.cameraStatus,
    });

    const [locResult, camStatus] = await Promise.all([
      requestLocationAndResolve(locale),
      requestCameraAccess(),
    ]);

    return updateSnapshot({
      locationStatus: locResult.status,
      cameraStatus: camStatus,
      cachedLocation: locResult.cachedLocation,
      locationMessage: locResult.message,
      promptedThisSession: true,
    });
  })().finally(() => {
    inFlightRequest = null;
  });

  return inFlightRequest;
}
