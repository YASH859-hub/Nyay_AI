import { createApiClient } from "./api-client";
import type {
  CategoryDetail,
  CategorySummary,
  DepartmentDetail,
  DepartmentSummary,
  PaginatedResponse,
  TalukaSummary,
  TalukaValidationResult,
} from "./reference-types";

const client = createApiClient();

export function getCategories(
  page = 1,
  pageSize = 20,
  departmentId?: string,
  signal?: AbortSignal,
) {
  return client.get<PaginatedResponse<CategorySummary>>("/categories", {
    params: { page, page_size: pageSize, department_id: departmentId },
    signal,
  });
}

export function getCategory(categoryId: string, signal?: AbortSignal) {
  return client.get<CategoryDetail>(
    `/categories/${encodeURIComponent(categoryId)}`,
    { signal },
  );
}

export function getDepartments(
  page = 1,
  pageSize = 20,
  talukaName?: string,
  signal?: AbortSignal,
) {
  return client.get<PaginatedResponse<DepartmentSummary>>("/departments", {
    params: { page, page_size: pageSize, taluka_name: talukaName },
    signal,
  });
}

export function getDepartment(departmentId: string, signal?: AbortSignal) {
  return client.get<DepartmentDetail>(
    `/departments/${encodeURIComponent(departmentId)}`,
    { signal },
  );
}

export function getDepartmentCategories(
  departmentId: string,
  page = 1,
  pageSize = 20,
  signal?: AbortSignal,
) {
  return client.get<PaginatedResponse<CategorySummary>>(
    `/departments/${encodeURIComponent(departmentId)}/categories`,
    { params: { page, page_size: pageSize }, signal },
  );
}

export function getTalukas(
  page = 1,
  pageSize = 20,
  signal?: AbortSignal,
) {
  return client.get<PaginatedResponse<TalukaSummary>>("/talukas", {
    params: { page, page_size: pageSize },
    signal,
  });
}

export function validateTaluka(name: string, signal?: AbortSignal) {
  return client.get<TalukaValidationResult>("/talukas/validate", {
    params: { name },
    signal,
  });
}
