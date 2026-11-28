import type { Metadata } from "next";
import { Suspense } from "react";
import { PrsView } from "@/components/app/prs/prs-view";

export const metadata: Metadata = { title: "Pull Requests" };

export default function PrsPage() {
  return (
    <Suspense fallback={null}>
      <PrsView />
    </Suspense>
  );
}
