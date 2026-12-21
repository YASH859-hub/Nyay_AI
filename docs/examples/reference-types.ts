export interface PaginatedResponse<T> {
  items: T[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  has_next: boolean;
  has_previous: boolean;
}

export interface CategorySummary {
  category_id: string;
  category: string;
  subcategory: string;
}

export interface CategoryDetail extends CategorySummary {
  responsible_department_id: string;
  responsible_department: string;
  sla_days: number;
}

export interface DepartmentSummary {
  department_id: string;
  department_name: string;
  service_scope: string;
}

export interface DepartmentDetail extends DepartmentSummary {
  jurisdiction_type: string;
  jurisdiction_mapping: string;
}

export interface TalukaSummary {
  name: string;
}

export interface TalukaValidationResult {
  name: string;
  valid: boolean;
  canonical_name: string | null;
}

export interface ApiFieldError {
  field: string;
  message: string;
}

export interface ApiError {
  error: {
    code: string;
    message: string;
    fields?: ApiFieldError[];
  };
}
