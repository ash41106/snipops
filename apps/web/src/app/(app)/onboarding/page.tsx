import type { Metadata } from "next";
import { Suspense } from "react";
import { OnboardingView } from "@/components/app/onboarding/onboarding-view";

export const metadata: Metadata = { title: "Onboarding" };

export default function OnboardingPage() {
  return (
    <Suspense fallback={null}>
      <OnboardingView />
    </Suspense>
  );
}
