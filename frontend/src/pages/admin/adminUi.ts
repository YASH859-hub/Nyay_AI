export function formatAdminDate(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "—";
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(d);
}

export function formatAdminDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "—";
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(d);
}

export function statusBadgeTone(status: string): string {
  switch (status.toUpperCase()) {
    case "RESOLVED":
    case "CLOSED":
    case "COMPLETED":
    case "SUCCEEDED":
    case "DELIVERED":
    case "READY":
      return "green";
    case "IN_PROGRESS":
    case "ASSIGNED":
    case "PROCESSING":
      return "blue";
    case "REOPENED":
    case "OVERDUE":
    case "FAILED":
    case "DEAD_LETTER":
    case "DENIED":
    case "ESCALATED_LOOP_BLOCKED":
      return "red";
    case "SUBMITTED":
    case "PENDING":
    case "RETRY_PENDING":
    case "BLOCKED":
    case "HUMAN_REVIEW_REQUIRED":
    case "ACTION_REQUIRED":
      return "amber";
    default:
      return "slate";
  }
}

export function priorityBadgeTone(priority: string): string {
  switch (priority.toUpperCase()) {
    case "CRITICAL":
      return "red";
    case "HIGH":
      return "amber";
    case "MEDIUM":
      return "blue";
    case "LOW":
      return "slate";
    default:
      return "slate";
  }
}

export function getGreetingLabel(): string {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

export function humanizeEnum(value: string | null | undefined): string {
  if (!value) return "—";
  return value.replaceAll("_", " ");
}
