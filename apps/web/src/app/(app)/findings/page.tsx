import type { Metadata } from "next";
import { Suspense } from "react";
import { FindingsView } from "@/components/app/findings/findings-view";

export const metadata: Metadata = { title: "Findings" };

export default function FindingsPage() {
  return (
    <Suspense fallback={null}>
      <FindingsView />
    </Suspense>
  );
}
