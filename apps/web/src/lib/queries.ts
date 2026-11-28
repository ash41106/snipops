"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import type { FindingFilters } from "@/lib/api/types";

export const qk = {
  me: ["me"] as const,
  dashboard: ["dashboard"] as const,
  findings: (f: FindingFilters) => ["findings", f] as const,
  finding: (id: string) => ["finding", id] as const,
  telemetry: (id: string) => ["telemetry", id] as const,
  job: (id: string) => ["job", id] as const,
  scan: (id: string) => ["scan", id] as const,
  prs: (p: { state?: string; limit?: number; offset?: number }) => ["prs", p] as const,
  pr: (id: string) => ["pr", id] as const,
  ledgerSummary: ["ledger", "summary"] as const,
  ledgerEntries: (p: { limit?: number; offset?: number }) => ["ledger", "entries", p] as const,
  policy: ["policy"] as const,
  audit: (p: { limit?: number; offset?: number; action?: string }) => ["audit", p] as const,
  awsTemplate: ["onboarding", "aws-template"] as const,
  cloudAccounts: ["cloud-accounts"] as const,
  gitConnections: ["git-connections"] as const,
};

export const useMe = () => useQuery({ queryKey: qk.me, queryFn: api.auth.me, staleTime: 60_000, retry: false });

export const useDashboard = () => useQuery({ queryKey: qk.dashboard, queryFn: api.dashboard.summary });

export const useFindings = (filters: FindingFilters) =>
  useQuery({ queryKey: qk.findings(filters), queryFn: () => api.findings.list(filters), placeholderData: keepPreviousData });

export const useFinding = (id: string) => useQuery({ queryKey: qk.finding(id), queryFn: () => api.findings.get(id) });

export const useTelemetry = (id: string) =>
  useQuery({ queryKey: qk.telemetry(id), queryFn: () => api.findings.telemetry(id, "1h"), staleTime: 5 * 60_000 });

const done = (s?: string) => s === "completed" || s === "failed";

/** Poll a generic job (remediation, demo reset) until terminal. */
export const useJob = (id: string | null, intervalMs = 700) =>
  useQuery({
    queryKey: id ? qk.job(id) : ["job", "none"],
    queryFn: () => api.jobs.get(id as string),
    enabled: !!id,
    refetchInterval: (q) => (done(q.state.data?.status) ? false : intervalMs),
    staleTime: 0,
  });

/** Poll a scan job via the scans status endpoint. */
export const useScanJob = (id: string | null, intervalMs = 700) =>
  useQuery({
    queryKey: id ? qk.scan(id) : ["scan", "none"],
    queryFn: () => api.scans.status(id as string),
    enabled: !!id,
    refetchInterval: (q) => (done(q.state.data?.status) ? false : intervalMs),
    staleTime: 0,
  });

export const usePrs = (p: { state?: string; limit?: number; offset?: number }) =>
  useQuery({ queryKey: qk.prs(p), queryFn: () => api.prs.list(p), placeholderData: keepPreviousData });

export const usePr = (id: string) => useQuery({ queryKey: qk.pr(id), queryFn: () => api.prs.get(id) });

export const useLedgerSummary = () => useQuery({ queryKey: qk.ledgerSummary, queryFn: api.ledger.summary });

export const useLedgerEntries = (p: { limit?: number; offset?: number }) =>
  useQuery({ queryKey: qk.ledgerEntries(p), queryFn: () => api.ledger.entries(p), placeholderData: keepPreviousData });

export const usePolicy = () => useQuery({ queryKey: qk.policy, queryFn: api.policies.get });

export const useAuditLogs = (p: { limit?: number; offset?: number; action?: string }) =>
  useQuery({ queryKey: qk.audit(p), queryFn: () => api.audit.list(p), placeholderData: keepPreviousData });

export const useAwsTemplate = (enabled = true) =>
  useQuery({ queryKey: qk.awsTemplate, queryFn: api.onboarding.awsTemplate, enabled, staleTime: Infinity });

export const useCloudAccounts = () => useQuery({ queryKey: qk.cloudAccounts, queryFn: api.cloudAccounts.list });

export const useGitConnections = () => useQuery({ queryKey: qk.gitConnections, queryFn: api.git.list });
