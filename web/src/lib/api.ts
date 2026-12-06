// Thin fetch wrapper. All calls go to same-origin /api/* (proxied to FastAPI by next.config.ts).
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

type Init = RequestInit & { json?: unknown };

export async function api<T>(path: string, init: Init = {}): Promise<T> {
  const { json, headers, body, ...rest } = init;
  const res = await fetch(`/api${path}`, {
    credentials: "include",
    ...rest,
    headers: { ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...(headers ?? {}) },
    body: json !== undefined ? JSON.stringify(json) : body,
  });
  if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/auth")) {
    window.location.href = "/login";
  }
  if (!res.ok) {
    let msg: unknown = res.statusText;
    try {
      const b = await res.json();
      msg = b.detail ?? b.message ?? b;
    } catch {}
    throw new ApiError(res.status, typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const post = <T>(path: string, json?: unknown) => api<T>(path, { method: "POST", json: json ?? {} });
