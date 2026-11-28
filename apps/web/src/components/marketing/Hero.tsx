"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import NumberFlow from "@number-flow/react";
import { Popover } from "radix-ui";
import { Menu, Plus, X } from "lucide-react";
import { Wordmark } from "@/components/brand/Logo";
import { DemoButton } from "./demo";
import { RibbonLayer } from "./RibbonLayer";

const LINKS = [
  { href: "/", label: "Home" },
  { href: "#how", label: "How it works" },
  { href: "#safety", label: "Safety" },
  { href: "#pricing", label: "Pricing" },
  { href: "#faq", label: "FAQ" },
];

function Nav() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <header className="mk-nav">
      <Link href="/" aria-label="SnipOps home" className="mk-nav-brand">
        <Wordmark />
      </Link>
      <nav className="mk-nav-links" aria-label="Primary">
        {LINKS.map((l) => (
          <a key={l.label} href={l.href}>{l.label}</a>
        ))}
      </nav>
      <div className="mk-nav-end">
        <DemoButton className="mk-nav-demo">Launch live demo</DemoButton>
        <Link href="/register" className="mk-btn mk-btn--dark mk-btn--sm">Get Started</Link>
        <button className="mk-burger" aria-label={open ? "Close menu" : "Open menu"} aria-expanded={open} aria-controls="mk-menu" onClick={() => setOpen(!open)}>
          {open ? <X size={18} /> : <Menu size={18} />}
        </button>
      </div>
      {open && (
        <div className="mk-menu" id="mk-menu">
          {LINKS.map((l) => (
            <a key={l.label} href={l.href} onClick={() => setOpen(false)}>{l.label}</a>
          ))}
          <Link href="/login" onClick={() => setOpen(false)}>Sign in</Link>
          <DemoButton className="mk-btn mk-btn--ghost">Launch live demo</DemoButton>
        </div>
      )}
    </header>
  );
}

const STATS = [
  {
    key: "waste",
    tone: "cream",
    label: "waste surfaced in the 90-day Acme demo",
    detail: "Across 42 resources and ≈$58k/mo of spend in the Acme Cloud Corp demo world, SnipOps detected ≈$18.4k/mo of provable waste. Every dollar traces to a statistic and a Terraform line.",
    n: 18.4, prefix: "$", suffix: "k/mo", dp: 1,
  },
  {
    key: "perm",
    tone: "rose",
    label: "write permissions — read-only IAM; every change ships as a PR you merge",
    detail: "SnipOps can read telemetry and billing, never modify infrastructure. Changes arrive as a GitHub pull request, validated in an air-gapped sandbox, and a human merges.",
    n: 0, prefix: "", suffix: "", dp: 0,
  },
  {
    key: "gate",
    tone: "cream",
    label: "minimum safety score before any PR is drafted",
    detail: "Static and runtime blast radius are scored together. Below 0.85 the circuit breaker holds and the finding becomes an advisory, not a patch.",
    n: 0.85, prefix: "", suffix: "", dp: 2,
  },
];

function StatCard({ s, i, ready }: { s: (typeof STATS)[number]; i: number; ready: boolean }) {
  return (
    <motion.div
      className={`mk-stat mk-stat--${s.tone}`}
      initial={{ opacity: 0, y: 36 }}
      animate={ready ? { opacity: 1, y: 0 } : undefined}
      transition={{ duration: 0.9, delay: 0.85 + i * 0.1, ease: [0.16, 1, 0.3, 1] }}
    >
      <div className="mk-stat-num"><NumberFlow value={ready ? s.n : 0} prefix={s.prefix} suffix={s.suffix} format={{ minimumFractionDigits: s.dp, maximumFractionDigits: s.dp }} transformTiming={{ duration: 1400, easing: "cubic-bezier(.16,1,.3,1)" }} /></div>
      <p>{s.label}</p>
      <Popover.Root>
        <Popover.Trigger className="mk-plus" aria-label={`More detail: ${s.label}`}>
          <Plus size={18} strokeWidth={2} />
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Content className="mk-pop" sideOffset={10} collisionPadding={16}>
            {s.detail}
            <Popover.Arrow className="mk-pop-arrow" />
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>
    </motion.div>
  );
}

export function Hero() {
  const reduce = useReducedMotion();
  const [ready, setReady] = useState(false);
  useEffect(() => setReady(true), []);
  const rise = (d: number) => ({
    initial: reduce ? false : { opacity: 0, y: 28 },
    animate: { opacity: 1, y: 0 },
    transition: { duration: 0.9, delay: d, ease: [0.16, 1, 0.3, 1] as const },
  });
  return (
    <>
      <section className="mk-sheet mk-hero" id="top">
        <RibbonLayer />
        <motion.div initial={reduce ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.8 }}>
          <Nav />
        </motion.div>
        <div className="mk-hero-body">
          <h1 className="mk-hero-h1">
            <motion.span className="mk-line" {...rise(0.15)}>
              <b className="mk-serif">Your</b> Autonomous
            </motion.span>
            <motion.span className="mk-line" {...rise(0.3)}>
              Agent for <b className="mk-serif">Cloud W<span className="mk-kern">aste</span></b>
            </motion.span>
          </h1>
          <motion.p className="mk-hero-sub" {...rise(0.5)}>
            SnipOps proves the waste, finds the exact Terraform line, and opens a pull request you can merge.
          </motion.p>
          <motion.div className="mk-hero-cta" {...rise(0.65)}>
            <Link href="/register" className="mk-btn mk-btn--dark">Get Started</Link>
            <DemoButton className="mk-btn mk-btn--ghost">Launch live demo</DemoButton>
          </motion.div>
        </div>
      </section>
      <div className="mk-stats">
        {STATS.map((s, i) => (
          <StatCard key={s.key} s={s} i={i} ready={ready} />
        ))}
      </div>
    </>
  );
}
