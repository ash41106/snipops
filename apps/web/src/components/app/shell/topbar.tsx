"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { useTheme } from "next-themes";
import { toast } from "sonner";
import { LogOut, Loader2, Menu, Moon, Radar, Search, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Pill } from "@/components/app/primitives";
import { useScan } from "@/components/app/scan/scan-provider";
import { api } from "@/lib/api/client";
import { useMe } from "@/lib/queries";
import { Brand, NavList } from "./nav";

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  const dark = mounted && resolvedTheme === "dark";
  return (
    <Button variant="ghost" size="icon" aria-label="Toggle theme" onClick={() => setTheme(dark ? "light" : "dark")}>
      {dark ? <Sun /> : <Moon />}
    </Button>
  );
}

function ScanButton() {
  const { isRunning, job, starting, startScan, openOverlay } = useScan();
  if (isRunning) {
    return (
      <Button variant="outline" size="sm" onClick={openOverlay} className="gap-2 rounded-full border-coral/40 bg-coral/10">
        <Loader2 className="animate-spin text-coral" />
        <span className="hidden sm:inline">Scanning</span>
        <span className="font-mono tabular-nums">{Math.round(job?.progress_pct ?? 0)}%</span>
      </Button>
    );
  }
  return (
    <Button
      size="sm"
      disabled={starting}
      onClick={() => void startScan()}
      className="rounded-full bg-[#221b1a] px-3.5 text-[#fbf6f1] hover:bg-[#221b1a]/85 dark:bg-[#f5ece6] dark:text-[#15110f]"
    >
      <Radar /> <span className="hidden sm:inline">Run scan</span>
    </Button>
  );
}

export function Topbar({ onPalette }: { onPalette: () => void }) {
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const [menu, setMenu] = useState(false);
  const user = me.data?.user;
  const org = me.data?.org;

  const logout = async () => {
    try {
      await api.auth.logout();
    } catch {
      /* cookie may already be gone */
    }
    qc.clear();
    toast.success("Signed out");
    router.replace("/login");
  };

  const initials = (user?.full_name ?? "?")
    .split(" ")
    .map((p) => p[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();

  return (
    <header className="flex h-14 shrink-0 items-center gap-2 border-b bg-background/60 px-3 backdrop-blur-xl sm:px-4">
      <Button variant="ghost" size="icon" className="lg:hidden" aria-label="Open menu" onClick={() => setMenu(true)}>
        <Menu />
      </Button>
      <Sheet open={menu} onOpenChange={setMenu}>
        <SheetContent side="left" className="w-64 bg-sidebar p-4">
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <Brand className="mb-6" />
          <NavList onNavigate={() => setMenu(false)} />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate text-sm font-medium">{org?.name ?? "—"}</span>
        {org?.is_demo_mode && <Pill tone="coral">Demo</Pill>}
      </div>

      <button
        onClick={onPalette}
        className="ml-auto hidden h-8 w-64 items-center gap-2 rounded-full border bg-card/60 px-3 text-xs text-muted-foreground transition-colors hover:bg-card md:flex"
      >
        <Search className="size-3.5" />
        <span className="flex-1 text-left">Search findings, jump to…</span>
        <kbd className="rounded border px-1 font-mono text-[10px]">⌘K</kbd>
      </button>
      <Button variant="ghost" size="icon" className="ml-auto md:hidden" aria-label="Search" onClick={onPalette}>
        <Search />
      </Button>

      <ScanButton />
      <ThemeToggle />

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            aria-label="User menu"
            className="accent-gradient grid size-8 place-items-center rounded-full text-xs font-semibold text-white outline-none ring-offset-2 focus-visible:ring-2 focus-visible:ring-ring"
          >
            {initials}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuLabel>
            <p className="text-sm font-medium">{user?.full_name}</p>
            <p className="text-xs font-normal text-muted-foreground">{user?.email}</p>
            <p className="mt-1 text-[11px] font-normal capitalize text-muted-foreground">Role · {user?.role}</p>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => void logout()}>
            <LogOut /> Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>
  );
}
