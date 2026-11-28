"use client";

import { useMemo } from "react";
import dynamic from "next/dynamic";
import { useTheme } from "next-themes";
import { GitBranch } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "./surfaces";

const DiffViewer = dynamic(() => import("react-diff-viewer-continued"), {
  ssr: false,
  loading: () => <Skeleton className="h-32 w-full" />,
});

interface Hunk {
  oldStart: number;
  oldText: string;
  newText: string;
}
export interface FileDiff {
  path: string;
  added: number;
  removed: number;
  hunks: Hunk[];
}

/** Parse a unified diff (as produced by the Go hcl-patcher) into per-file hunks with old/new text. */
export function parseUnifiedDiff(diff: string): FileDiff[] {
  const files: FileDiff[] = [];
  let file: FileDiff | null = null;
  let hunk: { oldStart: number; o: string[]; n: string[] } | null = null;
  const flush = () => {
    if (file && hunk) file.hunks.push({ oldStart: hunk.oldStart, oldText: hunk.o.join("\n"), newText: hunk.n.join("\n") });
    hunk = null;
  };
  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith("diff --git")) {
      flush();
      const m = /b\/(.+)$/.exec(line);
      file = { path: m?.[1] ?? "file", added: 0, removed: 0, hunks: [] };
      files.push(file);
    } else if (line.startsWith("+++ ")) {
      const p = line.slice(4).replace(/^b\//, "");
      if (!file) {
        file = { path: p, added: 0, removed: 0, hunks: [] };
        files.push(file);
      } else if (p !== "/dev/null") file.path = p;
    } else if (line.startsWith("--- ")) {
      if (!file || file.hunks.length > 0 || hunk) {
        flush();
        file = { path: line.slice(4).replace(/^a\//, ""), added: 0, removed: 0, hunks: [] };
        files.push(file);
      }
    } else if (line.startsWith("@@")) {
      flush();
      const m = /@@ -(\d+)/.exec(line);
      hunk = { oldStart: m ? Number(m[1]) : 1, o: [], n: [] };
    } else if (hunk && file) {
      if (line.startsWith("+")) {
        hunk.n.push(line.slice(1));
        file.added++;
      } else if (line.startsWith("-")) {
        hunk.o.push(line.slice(1));
        file.removed++;
      } else if (line.startsWith("\\")) {
        /* "\ No newline at end of file" */
      } else {
        const t = line.startsWith(" ") ? line.slice(1) : line;
        hunk.o.push(t);
        hunk.n.push(t);
      }
    }
  }
  flush();
  return files.filter((f) => f.hunks.length > 0);
}

const diffStyles = {
  variables: {
    light: {
      diffViewerBackground: "transparent",
      addedBackground: "rgb(62 157 122 / 0.14)",
      addedGutterBackground: "rgb(62 157 122 / 0.22)",
      removedBackground: "rgb(200 71 63 / 0.12)",
      removedGutterBackground: "rgb(200 71 63 / 0.2)",
      wordAddedBackground: "rgb(62 157 122 / 0.32)",
      wordRemovedBackground: "rgb(200 71 63 / 0.28)",
      gutterBackground: "#f6eee7",
      gutterColor: "#6f6461",
      emptyLineBackground: "transparent",
      codeFoldBackground: "#f3eae2",
      codeFoldGutterBackground: "#efe3d9",
      codeFoldContentColor: "#6f6461",
      diffViewerColor: "#1e1817",
    },
    dark: {
      diffViewerBackground: "transparent",
      addedBackground: "rgb(79 191 151 / 0.14)",
      addedGutterBackground: "rgb(79 191 151 / 0.2)",
      removedBackground: "rgb(239 106 96 / 0.14)",
      removedGutterBackground: "rgb(239 106 96 / 0.22)",
      wordAddedBackground: "rgb(79 191 151 / 0.3)",
      wordRemovedBackground: "rgb(239 106 96 / 0.3)",
      gutterBackground: "#1a1513",
      gutterColor: "#a89c97",
      emptyLineBackground: "transparent",
      codeFoldBackground: "#221c1a",
      codeFoldGutterBackground: "#1f1917",
      codeFoldContentColor: "#a89c97",
      diffViewerColor: "#f5ece6",
    },
  },
  contentText: { fontFamily: "var(--font-geist-mono), ui-monospace, monospace", fontSize: "12px", lineHeight: "1.6" },
  gutter: { minWidth: 36 },
};

/** Split-view, theme-aware renderer for a unified diff (one section per file, one viewer per hunk). */
export function HclDiff({ diff, emptyTitle = "Patch is empty" }: { diff: string; emptyTitle?: string }) {
  const { resolvedTheme } = useTheme();
  const files = useMemo(() => parseUnifiedDiff(diff), [diff]);
  if (files.length === 0) return <EmptyState title={emptyTitle} description="The patcher produced no textual changes." className="py-8" />;
  return (
    <div className="space-y-4">
      {files.map((f) => (
        <div key={f.path} className="border-t first:border-t-0">
          <div className="flex items-center gap-2 border-b bg-muted/40 px-4 py-1.5 font-mono text-xs">
            <GitBranch className="size-3.5 shrink-0 text-muted-foreground" />
            <span className="truncate">{f.path}</span>
            <span className="ml-auto text-success">+{f.added}</span>
            <span className="text-danger">−{f.removed}</span>
          </div>
          <div className="scroll-thin overflow-x-auto text-[12px]">
            {f.hunks.map((h, i) => (
              <DiffViewer
                key={i}
                oldValue={h.oldText}
                newValue={h.newText}
                splitView
                useDarkTheme={resolvedTheme === "dark"}
                linesOffset={h.oldStart - 1}
                leftTitle={i === 0 ? "Current" : undefined}
                rightTitle={i === 0 ? "Patched" : undefined}
                styles={diffStyles}
              />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
