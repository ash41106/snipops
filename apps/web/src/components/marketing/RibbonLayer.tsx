"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

const Ribbon = dynamic(() => import("./Ribbon"), { ssr: false });

function hasWebGL() {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}

/** Static poster always sits underneath; the live WebGL ribbon fades in over it. */
export function RibbonLayer() {
  const ref = useRef<HTMLDivElement>(null);
  const [live, setLive] = useState(false);
  const [ready, setReady] = useState(false);
  const [visible, setVisible] = useState(true);

  useEffect(() => {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!reduce && hasWebGL()) setLive(true);
    const el = ref.current;
    if (!el) return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), { threshold: 0 });
    io.observe(el);
    const onVis = () => setVisible(!document.hidden && el.getBoundingClientRect().bottom > 0);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      io.disconnect();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);

  return (
    <div ref={ref} className="mk-ribbon" aria-hidden="true">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img className="mk-ribbon-poster" src="/brand/ribbon-poster.png" alt="" decoding="async" />
      {live && (
        <div className="mk-ribbon-live" data-ready={ready}>
          <Ribbon active={visible} onReady={() => setReady(true)} />
        </div>
      )}
    </div>
  );
}
