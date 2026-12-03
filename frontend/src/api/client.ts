/**
 * Minimal typed fetch wrapper.
 *
 * Milestone 1 only needs a single GET call for the health endpoint.
 * As real resources are added (Projects, Targets, Scans...), this file
 * should stay a thin `request<T>()` helper — resource-specific calls
 * belong in `src/features/<resource>/api.ts`, each with its own React
 * Query hooks, not piled up in this shared client.
 */

const DEFAULT_HEADERS: HeadersInit = {
  "Content-Type": "application/json",
};

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function request<TResponse>(path: string, init?: RequestInit): Promise<TResponse> {
  const token = sessionStorage.getItem("specter_access_token");
  const response = await fetch(path, {
    ...init,
    headers: {
      ...DEFAULT_HEADERS,
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
  });

  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as {
      detail?: string;
      title?: string;
    } | null;
    throw new ApiError(
      response.status,
      body?.detail ?? body?.title ?? `Request failed (${response.status})`,
    );
  }

  if (response.status === 204) return undefined as TResponse;
  return (await response.json()) as TResponse;
}
