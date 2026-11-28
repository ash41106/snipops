"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { BadgeDollarSign, GitPullRequest, LayoutDashboard, Rocket, Scissors, Search, Settings } from "lucide-react";
import { cn } from "@/lib/utils";

export const NAV = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard, keys: "G D" },
  { href: "/findings", label: "Findings", icon: Search, keys: "G F" },
  { href: "/prs", label: "Pull Requests", icon: GitPullRequest, keys: "G P" },
  { href: "/ledger", label: "Savings Ledger", icon: BadgeDollarSign, keys: "G L" },
  { href: "/onboarding", label: "Onboarding", icon: Rocket, keys: "G O" },
  { href: "/settings", label: "Settings", icon: Settings, keys: "G S" },
] as const;

export function Brand({ className }: { className?: string }) {
  return (
    <Link href="/dashboard" className={cn("flex items-center gap-2", className)} aria-label="SnipOps home">
      <span className="accent-gradient grid size-7 place-items-center rounded-lg text-white shadow-sm">
        <Scissors className="size-3.5 -rotate-45" />
      </span>
      <span className="font-display text-2xl leading-none tracking-tight">SnipOps</span>
    </Link>
  );
}

export function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Primary" className="flex flex-col gap-0.5">
      {NAV.map(({ href, label, icon: Icon, keys }) => {
        const active = pathname === href || pathname.startsWith(`${href}/`);
        return (
          <Link
            key={href}
            href={href}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            className={cn(
              "group relative flex h-9 items-center gap-2.5 rounded-lg px-2.5 text-sm transition-colors",
              active
                ? "bg-sidebar-accent font-medium text-sidebar-accent-foreground"
                : "text-muted-foreground hover:bg-sidebar-accent/60 hover:text-foreground",
            )}
          >
            {active && <span aria-hidden className="accent-gradient absolute -left-3 top-2 h-5 w-1 rounded-full" />}
            <Icon className={cn("size-4", active && "text-coral")} />
            <span className="flex-1">{label}</span>
            <kbd className="hidden font-mono text-[10px] tracking-wider text-muted-foreground/70 group-hover:inline">{keys}</kbd>
          </Link>
        );
      })}
    </nav>
  );
}

export function Sidebar() {
  return (
    <aside className="hidden w-60 shrink-0 flex-col gap-6 border-r border-sidebar-border bg-sidebar/80 px-3 py-4 backdrop-blur-xl lg:flex">
      <Brand className="px-2" />
      <NavList />
      <div className="mt-auto rounded-xl border border-dashed p-3 text-xs text-muted-foreground">
        <p className="font-medium text-foreground">Keyboard-first</p>
        <p className="mt-1">
          <kbd className="rounded border px-1 font-mono">⌘K</kbd> command palette. <kbd className="rounded border px-1 font-mono">G</kbd> then a letter to jump.
        </p>
      </div>
    </aside>
  );
}
