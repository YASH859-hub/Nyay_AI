import { api } from "./client";

export type StaffNotificationEventType =
  | "GRIEVANCE_REGISTERED"
  | "GRIEVANCE_ASSIGNED"
  | "SLA_WARNING"
  | "RESOLUTION_PROPOSED"
  | "GRIEVANCE_REOPENED"
  | "REMINDER"
  | "ESCALATION";

export interface StaffNotification {
  id: string;
  event_type: StaffNotificationEventType;
  title: string;
  message: string;
  grievance_id: string | null;
  grievance_reference: string | null;
  department_id: string | null;
  is_read: boolean;
  read_at: string | null;
  created_at: string;
}

export interface StaffNotificationListResponse {
  items: StaffNotification[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  has_next: boolean;
  has_previous: boolean;
  unread_count: number;
}

export interface StaffNotificationUnreadCountResponse {
  unread_count: number;
}

export interface StaffNotificationMarkReadResponse {
  id: string;
  is_read: boolean;
  read_at: string;
}

export interface StaffNotificationMarkAllReadResponse {
  marked_count: number;
}

export interface StaffNotificationParams {
  page?: number;
  page_size?: number;
  unread_only?: boolean;
  department_id?: string;
}

export const STAFF_NOTIFICATION_UNREAD_EVENT =
  "nyay:staff-notifications-unread";

export type StaffNotificationUnreadEventDetail = {
  unread_count: number;
};

export const staffNotificationApi = {
  async list(params: StaffNotificationParams = {}) {
    const response = await api.get<StaffNotificationListResponse>(
      "/staff/notifications",
      { params }
    );
    return response.data;
  },

  async getUnreadCount(departmentId?: string) {
    const response = await api.get<StaffNotificationUnreadCountResponse>(
      "/staff/notifications/unread-count",
      { params: departmentId ? { department_id: departmentId } : undefined }
    );
    return response.data;
  },

  async markRead(notificationId: string) {
    const response = await api.patch<StaffNotificationMarkReadResponse>(
      `/staff/notifications/${encodeURIComponent(notificationId)}/read`
    );
    return response.data;
  },

  async markAllRead(departmentId?: string) {
    const response = await api.post<StaffNotificationMarkAllReadResponse>(
      "/staff/notifications/read-all",
      undefined,
      { params: departmentId ? { department_id: departmentId } : undefined }
    );
    return response.data;
  },
};
