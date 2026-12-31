import { createContext, useContext } from "react";

export interface SupervisorDepartmentSelection {
  departmentId: string;
  setDepartmentId: (departmentId: string) => void;
}

export const SupervisorDepartmentContext =
  createContext<SupervisorDepartmentSelection | null>(null);

export function useSupervisorDepartment(): SupervisorDepartmentSelection {
  const selection = useContext(SupervisorDepartmentContext);
  if (!selection) {
    throw new Error("useSupervisorDepartment must be used within the supervisor portal.");
  }
  return selection;
}
