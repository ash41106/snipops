import type { Metadata } from "next";
import Link from "next/link";
import { Wordmark } from "@/components/brand/Logo";
import { Footer } from "@/components/marketing/Sections";

export const metadata: Metadata = {
  title: "Security and data handling",
  description: "What SnipOps can access, what it stores, and how that data is protected.",
};

const SECTIONS: { title: string; items: string[] }[] = [
  {
    title: "What SnipOps can access",
    items: [
      "AWS: a read-only IAM role in your account that SnipOps assumes with an external ID unique to your organization. The role has an explicit Deny on destructive and write actions.",
      "GitHub: a GitHub App you install on the repositories you choose. It opens pull requests on a branch and never pushes to your default branch.",
      "SnipOps never changes infrastructure itself. Every change is a pull request that a person on your team reviews and merges.",
    ],
  },
  {
    title: "What SnipOps stores",
    items: [
      "Your account: name, work email, role and a password hash.",
      "Resource inventory: IDs, names, tags, sizes and monthly cost of the resources it analyses.",
      "Telemetry summaries: statistics and a 6-hour downsampled copy of up to 90 days of metrics per resource.",
      "Findings with their evidence (including any code comments or commit messages quoted as evidence) and Terraform file paths, the pull requests it opened (title, description, diff, rollback script) and verified savings.",
      "An audit log of sign-ins, policy changes, overrides and pull requests. On PostgreSQL the application can add to it but not edit or delete it.",
      "Repositories are cloned into a temporary folder for each job and deleted when the job ends.",
    ],
  },
  {
    title: "How it is protected",
    items: [
      "On PostgreSQL deployments, each organization's data is isolated by row-level security in addition to checks in the application.",
      "Passwords are hashed with Argon2id. Sessions use an HTTP-only cookie, and signing out ends the session on the server.",
      "Slack webhook URLs are encrypted with AES-256-GCM, and only Slack addresses are accepted.",
      "Terraform from your repository is validated on a throwaway copy, with cloud credentials removed from its environment and remote module downloads blocked.",
      "Sign-in attempts are rate-limited per address and per account. Changing your password signs out every other session.",
    ],
  },
  {
    title: "Data that leaves SnipOps",
    items: [
      "SnipOps calls AWS, GitHub and, if you connect it, your Slack webhook.",
      "If the operator enables Claude, the Terraform snippets, code comments, commit messages, resource tags and resource facts relevant to a finding are sent to Anthropic's API to map resources to code, check intent and summarise pull requests. Without it, deterministic rules are used and labelled as such.",
    ],
  },
  {
    title: "Demo workspaces",
    items: [
      "The live demo uses a fictional company, Acme Cloud Corp. No real cloud account is involved, and each demo workspace is deleted after 24 hours.",
    ],
  },
];

export default function SecurityPage() {
  return (
    <main>
      <article className="mk-sheet mk-sec mk-doc">
        <div className="mk-wrap">
          <Link href="/" aria-label="SnipOps home">
            <Wordmark />
          </Link>
          <h1 className="mk-h2">
            Security and <span className="mk-serif">data handling.</span>
          </h1>
          <p className="mk-lede">What SnipOps can reach, what it keeps, and how it protects it.</p>
          {SECTIONS.map((s) => (
            <section key={s.title}>
              <h2>{s.title}</h2>
              <ul>
                {s.items.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      </article>
      <Footer />
    </main>
  );
}
