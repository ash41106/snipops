"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/client";
import { ErrorState } from "@/components/app/primitives";
import { ScanProvider } from "@/components/app/scan/scan-provider";
import { useGlobalShortcuts } from "@/hooks/use-shortcuts";
import { useMe } from "@/lib/queries";
import { CommandPalette } from "./command-palette";
import { DemoBanner, ResetDemoDialog } from "./demo-banner";
import { Sidebar } from "./nav";
import { Topbar } from "./topbar";

function Inner({ children }: { children: React.ReactNode }) {
  const me = useMe();
  const router = useRouter();
  const pathname = usePathname();
  const [palette, setPalette] = useState(false);
  const [reset, setReset] = useState(false);
  const toggle = useCallback(() => setPalette((p) => !p), []);
  useGlobalShortcuts(toggle);

  const unauthorized = me.error instanceof ApiError && me.error.status === 401;
  useEffect(() => {
    if (unauthorized) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
  }, [unauthorized, router, pathname]);

  return (
    <div className="flex h-dvh bg-frame lg:p-2">
      <div className="app-canvas flex min-w-0 flex-1 overflow-hidden lg:rounded-[22px] lg:border lg:shadow-[0_30px_80px_-40px_rgb(90_50_40/0.45)]">
        <Sidebar />
        <div className="flex min-w-0 flex-1 flex-col">
          <Topbar onPalette={() => setPalette(true)} />
          {me.data?.org.is_demo_mode && <DemoBanner onReset={() => setReset(true)} />}
          <main id="main" className="scroll-thin min-h-0 flex-1 overflow-y-auto">
            {me.isPending ? (
              <div className="space-y-4 p-6">
                <Skeleton className="h-8 w-56" />
                <Skeleton className="h-32 w-full" />
              </div>
            ) : me.isError ? (
              unauthorized ? null : <ErrorState error={me.error} onRetry={() => void me.refetch()} title="Can't reach SnipOps" />
            ) : (
              children
            )}
          </main>
        </div>
      </div>
      <CommandPalette open={palette} onOpenChange={setPalette} onReset={() => setReset(true)} />
      <ResetDemoDialog open={reset} onOpenChange={setReset} />
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={null}>
      <ScanProvider>
        <Inner>{children}</Inner>
      </ScanProvider>
    </Suspense>
  );
}
