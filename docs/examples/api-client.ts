import axios, { AxiosInstance } from "axios";

export function createApiClient(): AxiosInstance {
  return axios.create({
    baseURL: import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1",
    timeout: 10000,
  });
}
