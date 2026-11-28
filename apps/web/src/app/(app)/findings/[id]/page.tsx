import type { Metadata } from "next";
import { Suspense } from "react";
import { FindingDetailView } from "@/components/app/findings/finding-detail";

export const metadata: Metadata = { title: "Finding" };

export default async function FindingPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={null}>
      <FindingDetailView id={id} />
    </Suspense>
  );
}
