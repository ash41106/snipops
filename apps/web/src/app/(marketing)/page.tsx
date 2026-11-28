import { Hero } from "@/components/marketing/Hero";
import { Compare, Faq, FinalCta, Footer, Guardrail, Pricing, Problem, Safety } from "@/components/marketing/Sections";

export default function Landing() {
  return (
    <main>
      <Hero />
      <Problem />
      <Guardrail />
      <Safety />
      <Compare />
      <Pricing />
      <Faq />
      <FinalCta />
      <Footer />
    </main>
  );
}
