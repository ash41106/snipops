"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";

const GO: Record<string, string> = {
  d: "/dashboard",
  f: "/findings",
  p: "/prs",
  l: "/ledger",
  o: "/onboarding",
  s: "/settings",
};

export function isTypingTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false;
  return t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || t.getAttribute("role") === "combobox";
}

/** ⌘/Ctrl+K opens the palette; `g` then d/f/p/l/o/s navigates. */
export function useGlobalShortcuts(togglePalette: () => void) {
  const router = useRouter();
  const gAt = useRef(0);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        togglePalette();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      const k = e.key.toLowerCase();
      if (k === "g") {
        gAt.current = Date.now();
        return;
      }
      if (gAt.current && Date.now() - gAt.current < 900 && GO[k]) {
        gAt.current = 0;
        e.preventDefault();
        router.push(GO[k]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [router, togglePalette]);
}
