"use client";

import { useEffect, useState } from "react";
import { Check, Copy, Download } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type Lang = "bash" | "hcl" | "diff" | "yaml" | "text";

const cache = new Map<string, string>();

export function CodeBlock({
  code,
  lang = "bash",
  title,
  filename,
  className,
  maxHeight = 420,
  copyable = true,
}: {
  code: string;
  lang?: Lang;
  title?: string;
  filename?: string;
  className?: string;
  maxHeight?: number;
  copyable?: boolean;
}) {
  const key = `${lang}:${code}`;
  const [html, setHtml] = useState<string | null>(cache.get(key) ?? null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (lang === "text") return;
    const hit = cache.get(key);
    if (hit) {
      setHtml(hit);
      return;
    }
    let live = true;
    import("shiki")
      .then(({ codeToHtml }) =>
        codeToHtml(code, {
          lang: lang === "hcl" ? "hcl" : lang,
          themes: { light: "github-light", dark: "github-dark-default" },
          defaultColor: false,
        }),
      )
      .then((out) => {
        cache.set(key, out);
        if (live) setHtml(out);
      })
      .catch(() => {
        /* fall back to plain text */
      });
    return () => {
      live = false;
    };
  }, [key, code, lang]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      toast.success("Copied to clipboard");
      setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.error("Clipboard unavailable in this context");
    }
  };

  const download = () => {
    const blob = new Blob([code], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename ?? "snippet.txt";
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className={cn("overflow-hidden rounded-xl border bg-card/70", className)}>
      {(title || copyable || filename) && (
        <div className="flex items-center justify-between gap-2 border-b bg-muted/50 px-3 py-1.5">
          <span className="truncate font-mono text-[11px] text-muted-foreground">{title ?? filename ?? lang}</span>
          <div className="flex items-center gap-1">
            {filename && (
              <Button variant="ghost" size="xs" onClick={download} aria-label={`Download ${filename}`}>
                <Download /> Download
              </Button>
            )}
            {copyable && (
              <Button variant="ghost" size="xs" onClick={copy} aria-label="Copy code">
                {copied ? <Check /> : <Copy />} Copy
              </Button>
            )}
          </div>
        </div>
      )}
      <div className="scroll-thin overflow-auto font-mono text-[12px] leading-relaxed" style={{ maxHeight }}>
        {html ? (
          <div className="[&_pre]:m-0 [&_pre]:min-w-max [&_pre]:p-3" dangerouslySetInnerHTML={{ __html: html }} />
        ) : (
          <pre className="m-0 min-w-max p-3">{code}</pre>
        )}
      </div>
    </div>
  );
}
