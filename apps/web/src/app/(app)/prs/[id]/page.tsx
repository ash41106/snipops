import type { Metadata } from "next";
import { PrDetailView } from "@/components/app/prs/pr-detail";

export const metadata: Metadata = { title: "Pull request" };

export default async function PrPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <PrDetailView id={id} />;
}
