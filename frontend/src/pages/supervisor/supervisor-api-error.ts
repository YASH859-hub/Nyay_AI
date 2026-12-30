import axios from "axios";
import type { StaffGrievanceQueueItem } from "../../api/staff";

export function supervisorApiErrorMessage(error: unknown, fallback: string): string {
  if (!axios.isAxiosError(error)) return fallback;

  switch (error.response?.status) {
    case 401:
      return "Your session is no longer valid. Sign in again to continue.";
    case 403:
      return "Access denied. Your account is not authorised for this department action.";
    case 404:
      return "The requested department record is no longer available.";
    default:
      return fallback;
  }
}

export function supervisorCaseLabel(item: StaffGrievanceQueueItem): string {
  return item.content_redacted ? "Restricted grievance" : item.category;
}
