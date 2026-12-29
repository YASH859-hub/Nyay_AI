import { api } from './client'

export type PlatformRole = 'CITIZEN' | 'STAFF' | 'ADMIN'
export type DepartmentRole = 'OFFICER' | 'SUPERVISOR'

export interface DepartmentMembership {
  department_id: string
  department_role: DepartmentRole
}

export interface CurrentUser {
  user_id: string
  display_name: string | null
  platform_role: PlatformRole
  preferred_language: 'en' | 'hi' | 'mr'
  taluka_name: string | null
  is_active: boolean
  department_memberships: DepartmentMembership[]
}

export async function getCurrentUser(): Promise<CurrentUser> {
  const response = await api.get<CurrentUser>('/auth/me')
  return response.data
}
