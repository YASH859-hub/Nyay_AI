import axios from "axios";
import type { StaffGrievanceQueueItem } from "../../api/staff";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function backendMessage(error: unknown): string | null {
  if (!axios.isAxiosError(error)) return null;

  const responseData: unknown = error.response?.data;
  if (!isRecord(responseData) || !isRecord(responseData.error)) return null;

  const message = responseData.error.message;
  return typeof message === "string" && message.trim()
    ? message.trim()
    : null;
}

export function supervisorApiErrorMessage(error: unknown, fallback: string): string {
  if (!axios.isAxiosError(error)) return fallback;

  switch (error.response?.status) {
    case 401:
      return "Your session is no longer valid. Sign in again to continue.";
    case 403:
      return backendMessage(error)
        ?? "Access denied. Your account is not authorised for this department action.";
    case 404:
      return backendMessage(error)
        ?? "The requested department record is no longer available.";
    default:
      return backendMessage(error) ?? fallback;
  }
}

export function supervisorCaseLabel(item: StaffGrievanceQueueItem): string {
  return item.content_redacted ? "Restricted grievance" : item.category;
}
