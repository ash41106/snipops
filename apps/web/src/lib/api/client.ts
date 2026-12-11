/**
 * Minimal typed fetch layer for the SnipOps API.
 *
 * Browser requests go to the same-origin `/api/v1/*` path, which `next.config.ts` rewrites to
 * the FastAPI backend — the httpOnly `snipops_session` cookie therefore travels automatically
 * and no token is ever exposed to JavaScript. Server components can call `apiFetch` too; they
 * should forward the incoming cookie via `init.headers`.
 */
import type {
  ApiToken,
  AuditLog,
  AwsTemplate,
  CloudAccount,
  DashboardSummary,
  FindingDetail,
  FindingFilters,
  FindingSummary,
  GitConnection,
  GithubCallbackResult,
  Job,
  LedgerEntry,
  LedgerSummary,
  ListResponse,
  Me,
  Policy,
  PolicyUpdate,
  PullRequestDetail,
  PullRequestSummary,
  ScreamState,
  Session,
  TelemetryResponse,
} from "./types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function serverBase(): string {
  // During SSR there is no browser origin; talk to the backend directly.
  const origin = process.env.SNIPOPS_API_ORIGIN ?? "http://127.0.0.1:8000";
  return `${origin.replace(/\/$/, "")}${API_BASE}`;
}

export function apiUrl(path: string): string {
  const base = typeof window === "undefined" ? serverBase() : API_BASE;
  return `${base}${path.startsWith("/") ? path : `/${path}`}`;
}

export function toQuery(params: Record<string, unknown> | undefined): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    qs.set(key, String(value));
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  headers.set("Accept", headers.get("Accept") ?? "application/json");

  const res = await fetch(apiUrl(path), { credentials: "include", ...init, headers });
  if (!res.ok) {
    let code = `http_${res.status}`;
    let message = res.statusText || "Request failed";
    try {
      const body = (await res.json()) as { detail?: unknown };
      const detail = body?.detail;
      if (typeof detail === "string") {
        message = detail;
      } else if (detail && typeof detail === "object" && "message" in detail) {
        const d = detail as { code?: string; message?: string };
        code = d.code ?? code;
        message = d.message ?? message;
      } else if (Array.isArray(detail) && detail.length > 0) {
        // FastAPI validation errors
        const first = detail[0] as { msg?: string; loc?: unknown[] };
        code = "validation_error";
        message = first?.msg ?? message;
      }
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, code, message);
  }
  if (res.status === 204) return undefined as T;
  const contentType = res.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) return (await res.json()) as T;
  return (await res.text()) as unknown as T;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body ?? {}) });

/** Grouped endpoint helpers mirroring docs/CONTRACTS.md §4. */
export const api = {
  auth: {
    me: () => apiFetch<Me>("/auth/me"),
    login: (email: string, password: string) => apiFetch<Session>("/auth/login", json({ email, password })),
    register: (body: { org_name: string; full_name: string; email: string; password: string }) =>
      apiFetch<Session>("/auth/register", json(body)),
    demoSession: () => apiFetch<Session>("/auth/demo-session", json({})),
    logout: () => apiFetch<void>("/auth/logout", { method: "POST" }),
    changePassword: (current_password: string, new_password: string) =>
      apiFetch<Session>("/auth/change-password", json({ current_password, new_password })),
    apiTokens: () => apiFetch<{ items: ApiToken[] }>("/auth/api-tokens"),
    createApiToken: (body: { name: string; days: number; role: "viewer" | "engineer" }) =>
      apiFetch<ApiToken & { token: string }>("/auth/api-tokens", json(body)),
    revokeApiToken: (id: string) => apiFetch<void>(`/auth/api-tokens/${id}`, { method: "DELETE" }),
  },
  demo: {
    reset: () => apiFetch<{ job_id: string }>("/demo/reset", json({})),
  },
  dashboard: {
    summary: () => apiFetch<DashboardSummary>("/dashboard/summary"),
  },
  findings: {
    list: (filters?: FindingFilters) =>
      apiFetch<ListResponse<FindingSummary>>(`/findings${toQuery(filters as Record<string, unknown>)}`),
    get: (id: string) => apiFetch<FindingDetail>(`/findings/${id}`),
    telemetry: (id: string, resolution: "1h" | "6h" = "1h") =>
      apiFetch<TelemetryResponse>(`/findings/${id}/telemetry${toQuery({ resolution })}`),
    dismiss: (id: string, reason: string) => apiFetch<FindingSummary>(`/findings/${id}/dismiss`, json({ reason })),
    remediate: (id: string, body: { override_safety?: boolean; override_reason?: string } = {}) =>
      apiFetch<{ job_id: string }>(`/findings/${id}/remediate`, json(body)),
    screamStatus: (id: string) => apiFetch<ScreamState>(`/findings/${id}/scream-test`),
    screamStart: (id: string, wait_days: number) =>
      apiFetch<{ job_id: string }>(`/findings/${id}/scream-test`, json({ wait_days })),
    screamFinish: (id: string) => apiFetch<{ job_id: string }>(`/findings/${id}/scream-test/finish`, json({})),
    screamDemoScream: (id: string) => apiFetch<ScreamState>(`/findings/${id}/scream-test/demo-scream`, json({})),
  },
  jobs: {
    get: (id: string) => apiFetch<Job>(`/jobs/${id}`),
  },
  scans: {
    trigger: (cloud_account_id?: string) => apiFetch<{ job_id: string }>("/scans/trigger", json({ cloud_account_id })),
    status: (jobId: string) => apiFetch<Job>(`/scans/${jobId}/status`),
  },
  prs: {
    list: (params?: { state?: string; limit?: number; offset?: number }) =>
      apiFetch<ListResponse<PullRequestSummary>>(`/prs${toQuery(params)}`),
    get: (id: string) => apiFetch<PullRequestDetail>(`/prs/${id}`),
    rollbackUrl: (id: string) => apiUrl(`/prs/${id}/rollback.sh`),
    simulateMerge: (id: string) =>
      apiFetch<{ pr: PullRequestSummary; ledger: LedgerEntry[] }>(`/prs/${id}/simulate-merge`, json({})),
  },
  ledger: {
    summary: () => apiFetch<LedgerSummary>("/ledger/summary"),
    entries: (params?: { limit?: number; offset?: number }) =>
      apiFetch<ListResponse<LedgerEntry>>(`/ledger/entries${toQuery(params)}`),
    exportUrl: (format: "csv" | "json") => apiUrl(`/ledger/export${toQuery({ format })}`),
  },
  policies: {
    get: () => apiFetch<Policy>("/policies"),
    update: (body: PolicyUpdate) => apiFetch<Policy>("/policies", { method: "PUT", body: JSON.stringify(body) }),
  },
  audit: {
    list: (params?: { limit?: number; offset?: number; action?: string }) =>
      apiFetch<ListResponse<AuditLog>>(`/audit-logs${toQuery(params)}`),
  },
  onboarding: {
    awsTemplate: () => apiFetch<AwsTemplate>("/onboarding/aws-template"),
  },
  cloudAccounts: {
    list: () => apiFetch<ListResponse<CloudAccount>>("/cloud-accounts"),
    create: (body: {
      display_name: string;
      role_arn: string;
      regions: string[];
      tf_state_bucket?: string | null;
      tf_state_prefix?: string | null;
    }) => apiFetch<CloudAccount>("/cloud-accounts", json(body)),
    setRegions: (id: string, regions: string[]) =>
      apiFetch<CloudAccount>(`/cloud-accounts/${id}`, { ...json({ regions }), method: "PATCH" }),
    remove: (id: string) => apiFetch<void>(`/cloud-accounts/${id}`, { method: "DELETE" }),
  },
  git: {
    githubCallback: (installation_id: number, code: string, setup_action?: string) =>
      apiFetch<GithubCallbackResult>("/git-connections/github/callback", json({ installation_id, code, setup_action })),
    create: (body: { installation_id: number; grant: string; repo_full_name: string; default_branch?: string; root_dir?: string }) =>
      apiFetch<GitConnection>("/git-connections", json(body)),
    list: () => apiFetch<ListResponse<GitConnection>>("/git-connections"),
  },
} as const;

export type Api = typeof api;
