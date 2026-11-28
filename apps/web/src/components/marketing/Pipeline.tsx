"use client";

import { useId, useRef, useState } from "react";
import { motion, useMotionValueEvent, useScroll } from "motion/react";
import { Check, FileCode2, GitPullRequest } from "lucide-react";

const STAGES = [
  { t: "Telemetry scan", d: "Read-only CloudWatch, Cost Explorer and tag data for every resource, 90 days deep. Nothing is written, nothing is installed." },
  { t: "Statistical proof", d: "STL decomposition and FFT find the real seasonality. PELT locates regime changes. Rightsizing is constrained by P99.9, not averages." },
  { t: "Cloud-to-code mapping", d: "tfstate first, then the HCL AST, then a bounded Claude fallback. If no code owns the resource, you get a verified ClickOps runbook instead." },
  { t: "Blast radius & safety gate", d: "Static dependency reach plus runtime behavior, scored against a hard 0.85 gate and a human-intent guardrail read from your own comments." },
  { t: "Sandboxed patch & validation", d: "A comment-preserving hclwrite patch, then terraform validate with --network none. A rollback script is generated with it." },
  { t: "GitHub PR", d: "The pull request carries the evidence, the diff, the score and the rollback. Production changes are always human-reviewed." },
  { t: "Verified savings ledger", d: "After merge, the saving is checked against AWS Cost Explorer and written to an immutable ledger. Unverified dollars are never billed." },
];

function spark() {
  const pts: number[] = [];
  for (let d = 0; d < 90; d++) {
    const n = Math.sin(d * 12.9898) * 43758.5453;
    const noise = (n - Math.floor(n) - 0.5) * 5;
    const level = d < 58 ? 41 : 19;
    pts.push(level + 6 * Math.sin((2 * Math.PI * d) / 7) + noise);
  }
  return pts;
}

function Sparkline() {
  const gid = "sg" + useId().replace(/:/g, "");
  const data = spark();
  const W = 360;
  const H = 120;
  const x = (i: number) => (i / 89) * W;
  const y = (v: number) => H - 8 - (v / 60) * (H - 20);
  const path = data.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  return (
    <div className="mk-art-card">
      <div className="mk-art-row">
        <span>acme-prod-api-3 · CPU P99.9</span>
        <span className="mk-chip">m5.2xlarge</span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="CPU P99.9 over 90 days with a PELT changepoint at day 58" className="mk-spark">
        <defs>
          <linearGradient id={gid} x1="0" x2="0" y1="0" y2="1">
            <stop stopColor="#E07A7F" stopOpacity=".5" />
            <stop offset="1" stopColor="#E07A7F" stopOpacity="0" />
          </linearGradient>
        </defs>
        <path d={`${path}L${W} ${H}L0 ${H}Z`} fill={`url(#${gid})`} />
        <path d={path} fill="none" stroke="#C4575D" strokeWidth="1.6" strokeLinejoin="round" />
        <line x1={x(58)} x2={x(58)} y1="4" y2={H} stroke="#17110E" strokeDasharray="3 3" />
        <circle cx={x(58)} cy={y(30)} r="4" fill="#17110E" />
      </svg>
      <div className="mk-art-row mk-small">
        <span>PELT changepoint, day 58: 41% to 19%</span>
        <span>7-day cycle (FFT)</span>
      </div>
    </div>
  );
}

function Dial() {
  const v = 0.92;
  const r = 54;
  const c = Math.PI * r;
  const a = Math.PI * (1 - 0.85);
  return (
    <div className="mk-art-card mk-dial">
      <svg viewBox="0 0 140 84" role="img" aria-label="Safety score 0.92 against the 0.85 gate">
        <path d="M16 70 A54 54 0 0 1 124 70" fill="none" stroke="rgba(23,17,14,.1)" strokeWidth="10" strokeLinecap="round" />
        <path d="M16 70 A54 54 0 0 1 124 70" fill="none" stroke="#3F8F6B" strokeWidth="10" strokeLinecap="round" strokeDasharray={`${c * v} ${c}`} />
        <line x1={70 + 44 * Math.cos(a)} y1={70 - 44 * Math.sin(a)} x2={70 + 64 * Math.cos(a)} y2={70 - 64 * Math.sin(a)} stroke="#17110E" strokeWidth="2" />
      </svg>
      <div className="mk-dial-n">0.92</div>
      <div className="mk-small">
        safety score · gate 0.85 · <b>PASS</b>
      </div>
    </div>
  );
}

const DIFF: [string, string][] = [
  [" ", '  resource "aws_instance" "api" {'],
  [" ", "    # sized for the 2023 launch, ask @priya"],
  ["-", '-   instance_type = "m5.2xlarge"'],
  ["+", '+   instance_type = "m6i.large"'],
  [" ", "  }"],
];

function Artifact({ i }: { i: number }) {
  switch (i) {
    case 0:
      return (
        <div className="mk-art-card">
          <div className="mk-art-row">
            <span>Scanning</span>
            <span className="mk-chip">read-only</span>
          </div>
          {(
            [
              ["EC2 · 14", 86],
              ["RDS · 6", 64],
              ["EBS · 11", 72],
              ["Other · 11", 40],
            ] as const
          ).map(([n, w]) => (
            <div key={n} className="mk-bar">
              <span>{n}</span>
              <i style={{ width: `${w}%` }} />
            </div>
          ))}
          <div className="mk-small">42 resources · 90 days · 1-minute P99.9</div>
        </div>
      );
    case 1:
      return <Sparkline />;
    case 2:
      return (
        <div className="mk-art-card">
          <div className="mk-art-row">
            <span>acme-prod-api-3</span>
            <span className="mk-chip">tfstate hit</span>
          </div>
          <div className="mk-filechip">
            <FileCode2 size={16} /> envs/prod/compute.tf:42
          </div>
          <div className="mk-small">aws_instance.api · resolved via tfstate, confirmed in the HCL AST</div>
        </div>
      );
    case 3:
      return <Dial />;
    case 4:
      return (
        <div className="mk-art-card mk-diff">
          <pre aria-label="Terraform diff">
            {DIFF.map(([k, line]) => (
              <span key={line} className={k === "-" ? "mk-del" : k === "+" ? "mk-add" : undefined}>
                {line + "\n"}
              </span>
            ))}
          </pre>
          <div className="mk-ok">
            <Check size={15} /> terraform validate <span>--network none</span>
          </div>
        </div>
      );
    case 5:
      return (
        <div className="mk-art-card">
          <div className="mk-art-row">
            <span className="mk-pr">
              <GitPullRequest size={16} /> Right-size acme-prod-api-3
            </span>
            <span className="mk-chip mk-chip--open">Open</span>
          </div>
          <div className="mk-small">snipops-bot wants to merge 1 commit · envs/prod/compute.tf</div>
          <div className="mk-tags">
            <span>safety 0.92</span>
            <span>validated</span>
            <span>rollback.sh</span>
            <span>needs review</span>
          </div>
        </div>
      );
    default:
      return (
        <div className="mk-art-card">
          <div className="mk-art-row">
            <span>Ledger · immutable</span>
            <span className="mk-chip">Cost Explorer</span>
          </div>
          <div className="mk-ledger">
            <span>acme-prod-api-3</span>
            <span>m5.2xlarge to m6i.large</span>
            <b>verified −$210.24/mo</b>
          </div>
        </div>
      );
  }
}

export function Pipeline() {
  const ref = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState(0);
  const { scrollYProgress } = useScroll({ target: ref, offset: ["start start", "end end"] });
  useMotionValueEvent(scrollYProgress, "change", (p) =>
    setActive(Math.min(STAGES.length - 1, Math.max(0, Math.floor(p * STAGES.length)))),
  );
  const go = (i: number) => {
    const el = ref.current;
    if (!el || window.innerWidth < 1024) return;
    const top = el.getBoundingClientRect().top + window.scrollY;
    window.scrollTo({ top: top + ((i + 0.5) / STAGES.length) * (el.offsetHeight - window.innerHeight), behavior: "smooth" });
  };
  return (
    <div className="mk-pipe" ref={ref} id="pipeline">
      <div className="mk-pipe-stick">
        <ol className="mk-stages">
          {STAGES.map((s, i) => (
            <li key={s.t} data-active={i === active} data-done={i < active}>
              <button type="button" onClick={() => go(i)} aria-current={i === active ? "step" : undefined}>
                <span className="mk-stage-n">{i + 1}</span>
                <span className="mk-stage-t">{s.t}</span>
              </button>
              <p>{s.d}</p>
              <div className="mk-art-inline">
                <Artifact i={i} />
              </div>
            </li>
          ))}
        </ol>
        <div className="mk-art-panel" aria-hidden="true">
          <motion.div key={active} initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.45, ease: [0.16, 1, 0.3, 1] }}>
            <Artifact i={active} />
          </motion.div>
          <div className="mk-progress">
            <i style={{ height: `${((active + 1) / STAGES.length) * 100}%` }} />
          </div>
        </div>
      </div>
    </div>
  );
}
