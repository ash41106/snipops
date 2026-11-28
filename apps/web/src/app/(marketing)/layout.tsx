import type { Metadata } from "next";
import { didone } from "@/components/marketing/fonts";
import { DemoProvider } from "@/components/marketing/demo";
import "./marketing.css";

export const metadata: Metadata = {
  metadataBase: new URL(process.env.NEXT_PUBLIC_SITE_URL ?? "http://localhost:3100"),
  title: "SnipOps — the autonomous agent for cloud waste",
  description:
    "SnipOps proves AWS waste with statistics, maps it to the exact Terraform line, and opens a safe, reviewable pull request. Read-only IAM. Humans merge. Savings verified against Cost Explorer.",
  openGraph: {
    title: "SnipOps — your autonomous agent for cloud waste",
    description: "Dashboards don't delete waste. Pull requests do.",
    images: [{ url: "/og/snipops-og.png", width: 1200, height: 630, alt: "SnipOps" }],
    type: "website",
  },
  twitter: { card: "summary_large_image", images: ["/og/snipops-og.png"] },
};

export default function MarketingLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className={`mk-root ${didone.variable}`}>
      <DemoProvider>{children}</DemoProvider>
    </div>
  );
}
