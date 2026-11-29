import Link from "next/link";
import { Check, EyeOff, Gauge, GitPullRequest, Minus, ShieldCheck, ShieldX, WifiOff, Filter } from "lucide-react";
import { Wordmark } from "@/components/brand/Logo";
import { DemoButton } from "./demo";
import { Pipeline } from "./Pipeline";

export function Problem() {
  return (
    <section className="mk-sheet mk-sec">
      <div className="mk-wrap mk-center">
        <h2 className="mk-h2">
          Dashboards don&rsquo;t delete waste. <span className="mk-serif">Pull requests do.</span>
        </h2>
        <p className="mk-lede">
          Every cost tool can tell you an instance is oversized. Then a ticket sits for a quarter, because nobody knows which file owns it,
          whether prod will break, or if the odd-looking node is there on purpose. SnipOps closes that gap: it does the proof, the
          digging and the patch, and hands your team one diff to approve.
        </p>
      </div>
      <div className="mk-wrap" id="how">
        <Pipeline />
      </div>
    </section>
  );
}

export function Guardrail() {
  return (
    <section className="mk-sheet mk-sec">
      <div className="mk-wrap">
        <h2 className="mk-h2 mk-center">
          It knows <span className="mk-serif">when not to touch.</span>
        </h2>
        <p className="mk-lede mk-center">Cheap to cut is not the same as safe to cut. SnipOps reads intent from your code and behavior from your telemetry.</p>
        <div className="mk-two">
          <article className="mk-case mk-case--block">
            <div className="mk-case-head">
              <span className="mk-chip mk-chip--bad"><ShieldX size={14} /> Blocked · intent guardrail HIGH</span>
              <span className="mk-small">acme-failover-2 · 2% CPU</span>
            </div>
            <pre className="mk-code">
              <span className="mk-cmt"># Diwali/Black-Friday cold failover</span>
              {"\n"}resource &quot;aws_instance&quot; &quot;failover&quot; {"{"}
              {"\n"}  instance_type = &quot;m5.4xlarge&quot;
              {"\n"}
              {"}"}
            </pre>
            <p>
              Looks idle all year, which is exactly its job. The comment is read as human intent and the node is left alone. No PR, no
              score negotiation.
            </p>
          </article>
          <article className="mk-case">
            <div className="mk-case-head">
              <span className="mk-chip mk-chip--warn"><Gauge size={14} /> Advisory only · no PR</span>
              <span className="mk-small">acme-payroll-db · spikes on the 1st</span>
            </div>
            <svg viewBox="0 0 300 70" className="mk-spark" role="img" aria-label="Monthly utilization with a spike on the first of each month">
              <path d="M0 58 L40 58 L44 8 L52 58 L110 58 L114 10 L122 58 L180 58 L184 9 L192 58 L250 58 L254 10 L262 58 L300 58" fill="none" stroke="#C4575D" strokeWidth="1.6" />
            </svg>
            <p>
              Average utilization says &ldquo;downsize&rdquo;. P99.9 and the monthly cycle say otherwise. SnipOps flags the pattern,
              explains it, and never opens a patch.
            </p>
          </article>
        </div>
      </div>
    </section>
  );
}

const SAFETY = [
  { i: ShieldCheck, t: "Read-only IAM", d: "No write permission exists to misuse. Infrastructure only changes when a human merges." },
  { i: Gauge, t: "0.85 circuit breaker", d: "Below the safety score, SnipOps stops. It cannot be overridden by a bigger saving." },
  { i: GitPullRequest, t: "Prod is always reviewed", d: "Production patches are never auto-merged. Every one waits for a person." },
  { i: WifiOff, t: "Offline validation", d: "Terraform is validated on a throwaway copy, with your cloud credentials removed and remote downloads blocked." },
  { i: EyeOff, t: "No repository retention", d: "The clone is deleted when the job ends. Only the diff, file paths and quoted comments behind a finding are kept." },
  { i: Filter, t: "LLM data minimization", d: "If Claude is enabled, it sees only what relates to a finding: nearby code, comments, commits and resource facts. Never the whole repo." },
];

export function Safety() {
  return (
    <section className="mk-sheet mk-sec" id="safety">
      <div className="mk-wrap">
        <h2 className="mk-h2 mk-center">
          Built so it <span className="mk-serif">can&rsquo;t</span> hurt you.
        </h2>
        <p className="mk-lede mk-center">Six constraints, each enforced in the architecture rather than promised in a policy.</p>
        <ul className="mk-grid3">
          {SAFETY.map(({ i: Icon, t, d }) => (
            <li key={t} className="mk-glass">
              <Icon size={22} strokeWidth={1.4} aria-hidden />
              <h3>{t}</h3>
              <p>{d}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

type Mark = "yes" | "part" | "no";
const ROWS: [string, Mark, Mark, Mark][] = [
  ["Proves waste against seasonality and changepoints", "yes", "no", "part"],
  ["Maps a resource to the exact Terraform file and line", "yes", "no", "no"],
  ["Reads human intent and scores blast radius", "yes", "no", "no"],
  ["Opens a reviewable pull request", "yes", "no", "no"],
  ["Validates the patch offline before review", "yes", "no", "no"],
  ["Verifies realized savings against billing", "yes", "part", "no"],
  ["Needs zero write access", "yes", "yes", "yes"],
];
const LABEL: Record<Mark, string> = { yes: "Yes", part: "Partial", no: "No" };

function Cell({ m }: { m: Mark }) {
  return (
    <td data-m={m}>
      {m === "yes" ? <Check size={16} aria-hidden /> : m === "part" ? <Minus size={16} aria-hidden /> : <span className="mk-dot" aria-hidden />}
      <span className="mk-sr">{LABEL[m]}</span>
    </td>
  );
}

export function Compare() {
  return (
    <section className="mk-sheet mk-sec">
      <div className="mk-wrap">
        <h2 className="mk-h2 mk-center">
          Insight is easy. <span className="mk-serif">Safe change</span> is the job.
        </h2>
        <div className="mk-table-wrap">
          <table className="mk-table">
            <thead>
              <tr>
                <th scope="col"><span className="mk-sr">Capability</span></th>
                <th scope="col" className="mk-us">SnipOps</th>
                <th scope="col">Cost dashboards</th>
                <th scope="col">Native recommenders</th>
              </tr>
            </thead>
            <tbody>
              {ROWS.map(([name, a, b, c]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <Cell m={a} />
                  <Cell m={b} />
                  <Cell m={c} />
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

const PLANS = [
  { n: "Outcome", p: "20%", u: "of verified savings", d: "No verified saving, no invoice.", f: ["Every saving confirmed in Cost Explorer", "Full pipeline, read-only IAM", "Immutable savings ledger"], dark: false },
  { n: "Growth", p: "$2,000", u: "per month", d: "Flat and predictable for a growing estate.", f: ["Everything in Outcome", "Pull requests across your repos", "Policy and guardrail tuning"], dark: true },
  { n: "Enterprise", p: "$10,000", u: "per month", d: "For regulated, multi-account organizations.", f: ["Everything in Growth", "Self-hosted deployment option", "Priority support"], dark: false },
];

export function Pricing() {
  return (
    <section className="mk-sheet mk-sec" id="pricing">
      <div className="mk-wrap">
        <h2 className="mk-h2 mk-center">
          Pay for <span className="mk-serif">savings,</span> not seats.
        </h2>
        <p className="mk-lede mk-center">Start on outcome pricing and only pay when the ledger says the money is gone.</p>
        <div className="mk-plans">
          {PLANS.map((p) => (
            <article key={p.n} className={`mk-plan${p.dark ? " mk-plan--hot" : ""}`}>
              <h3>{p.n}</h3>
              <div className="mk-price">
                <span className="mk-serif">{p.p}</span>
                <small>{p.u}</small>
              </div>
              <p>{p.d}</p>
              <ul>
                {p.f.map((f) => (
                  <li key={f}><Check size={15} aria-hidden /> {f}</li>
                ))}
              </ul>
              <DemoButton className={`mk-btn ${p.dark ? "mk-btn--light" : "mk-btn--dark"}`}>Try the live demo</DemoButton>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}

const FAQ = [
  ["What permissions does SnipOps need?", "Read-only IAM: CloudWatch metrics, Cost Explorer and resource describe calls. There is no write permission to grant, so SnipOps cannot change your infrastructure. Changes arrive only as GitHub pull requests."],
  ["Can it break production?", "Not on its own. Anything below the safety threshold (0.85 by default) is not patched unless an admin overrides it with a recorded reason. Production changes are always human-reviewed, every patch is validated offline, and each PR ships a rollback script."],
  ["Does it touch databases?", "It can analyze them, and it treats stateful resources with the strictest blast-radius scoring. Spiky workloads like a payroll database that peaks on the 1st get an advisory, never an automatic downsize."],
  ["What if a resource was created by hand (ClickOps)?", "When no Terraform owns the resource, SnipOps does not guess. It produces a verified ClickOps runbook with the exact console steps and a rollback, and flags the resource as unmanaged."],
  ["What data goes to the LLM?", "Nothing unless the operator enables Claude. Then it receives what relates to a finding: nearby Terraform, code comments, commit messages, resource tags and resource facts. Your whole repository is not sent."],
  ["Does it handle for_each and modules?", "Yes. Mapping goes through tfstate addresses and the HCL AST, so instances created by for_each, count and nested modules resolve to the block that actually defines them."],
  ["How are savings verified?", "After a PR merges, SnipOps compares the real AWS Cost Explorer spend against the baseline and writes the result to an immutable ledger. Only verified savings count toward outcome pricing."],
  ["Can we self-host it?", "Self-hosted deployment is available on the Enterprise plan, so telemetry and code analysis stay inside your own environment."],
];

export function Faq() {
  return (
    <section className="mk-sheet mk-sec" id="faq">
      <div className="mk-wrap mk-faq">
        <h2 className="mk-h2">
          Questions, <span className="mk-serif">answered.</span>
        </h2>
        <div>
          {FAQ.map(([q, a]) => (
            <details key={q} className="mk-qa">
              <summary>{q}</summary>
              <p>{a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}

export function FinalCta() {
  return (
    <section className="mk-sheet mk-cta">
      <div className="mk-wrap mk-center">
        <h2 className="mk-h2">
          See <span className="mk-serif">$17.7k a month</span> turn into a pull request.
        </h2>
        <p className="mk-lede">Spin up the Acme Cloud Corp sandbox. No AWS account, no credentials, under a minute.</p>
        <div className="mk-hero-cta">
          <DemoButton className="mk-btn mk-btn--dark">Launch live demo</DemoButton>
          <Link href="/register" className="mk-btn mk-btn--ghost">Create a workspace</Link>
        </div>
      </div>
    </section>
  );
}

export function Footer() {
  return (
    <footer className="mk-sheet mk-footer">
      <div className="mk-wrap mk-foot">
        <div>
          <Wordmark />
          <p>The autonomous agent for cloud waste. Read-only. Humans merge.</p>
        </div>
        <nav aria-label="Footer">
          <Link href="/#how">How it works</Link>
          <Link href="/#safety">Safety</Link>
          <Link href="/#pricing">Pricing</Link>
          <Link href="/#faq">FAQ</Link>
          <Link href="/security">Security &amp; data</Link>
          <Link href="/login">Sign in</Link>
        </nav>
        <small>© 2026 SnipOps. Acme Cloud Corp is a fictional demo company.</small>
      </div>
    </footer>
  );
}
