import type { Metadata } from "next";
import { LedgerView } from "@/components/app/ledger/ledger-view";

export const metadata: Metadata = { title: "Savings Ledger" };

export default function LedgerPage() {
  return <LedgerView />;
}
