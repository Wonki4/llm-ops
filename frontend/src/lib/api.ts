export class AuthError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AuthError";
  }
}

const OWN_MESSAGE = "Value error, ";

/** One entry of a 422 validation array as a line the reader can act on. */
function formatFieldError(entry: unknown): string {
  if (typeof entry === "string") return entry;
  const { msg, loc } = (entry ?? {}) as { msg?: unknown; loc?: unknown };
  const text = formatDetail(msg ?? entry);
  // A validator's own message says what it is about. The built-in ones ("Input should be less
  // than or equal to 1000") do not, so they get the field they came from.
  if (text.startsWith(OWN_MESSAGE)) return text.slice(OWN_MESSAGE.length);
  const path = Array.isArray(loc) ? loc.slice(loc[0] === "body" ? 1 : 0).join(".") : "";
  return path ? `${path}: ${text}` : text;
}

/** Flatten FastAPI `detail` (string, 422 validation array, or object) into a readable message. */
export function formatDetail(detail: unknown): string {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map(formatFieldError).filter(Boolean).join("; ");
  if (typeof detail === "object") {
    const { message: m, items } = detail as { message?: unknown; items?: unknown };
    if (typeof m !== "string") return JSON.stringify(detail);
    // A refusal that names what it refused: the names are the part the reader can act on.
    const named = Array.isArray(items) ? items.filter((item): item is string => typeof item === "string") : [];
    return named.length ? `${m}: ${named.join("; ")}` : m;
  }
  return String(detail);
}

export async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const proxyPath = path.replace(/^\/api\//, "/api/proxy/");

  const headers: HeadersInit = {
    "Content-Type": "application/json",
    ...options.headers,
  };

  const res = await fetch(proxyPath, { ...options, headers });

  if (res.status === 401) {
    if (typeof window !== "undefined") {
      const returnTo = encodeURIComponent(window.location.pathname + window.location.search);
      window.location.replace(`/api/proxy/auth/login?return_to=${returnTo}`);
    }
    throw new AuthError("Session expired. Please log in again.");
  }

  if (!res.ok) {
    const error = await res.json().catch(() => ({ detail: res.statusText }));
    throw Object.assign(new Error(formatDetail(error.detail) || `API Error ${res.status}`), { status: res.status });
  }
  return res.json();
}
