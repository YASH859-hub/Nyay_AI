import axios, { type AxiosInstance, type AxiosError } from "axios";
import type { ApiError } from "./reference-types";

export function createApiClient(): AxiosInstance {
  return axios.create({
    baseURL: import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1",
    timeout: 10000,
  });
}

export function getApiError(error: unknown): ApiError | null {
  if (axios.isAxiosError<ApiError>(error)) {
    const axiosError = error as AxiosError<ApiError>;
    return axiosError.response?.data ?? null;
  }
  return null;
}
