import type { Metadata } from "next";
import { didone } from "@/components/marketing/fonts";
import { AuthShell } from "@/components/marketing/AuthForm";
import "../../(marketing)/marketing.css";

export const metadata: Metadata = { title: "Create your workspace — SnipOps" };

export default function Page() {
  return (
    <div className={`mk-root ${didone.variable}`}>
      <AuthShell mode="register" />
    </div>
  );
}
