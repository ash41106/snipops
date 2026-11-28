package patcher

import (
	"bytes"
	"os"
	"sort"

	"github.com/hashicorp/hcl/v2/hclwrite"
)

// Fmt implements `fmt [--check]` over a file or directory (recursive).
// In check mode nothing is written; Formatted=false lists the offenders.
func Fmt(root, file, dir string, check bool) (*Result, *Error) {
	ws, e := NewWorkspace(root)
	if e != nil {
		return nil, e
	}
	var paths []string
	if file != "" {
		abs, _, e := ws.resolve(file)
		if e != nil {
			return nil, e
		}
		paths = []string{abs}
	} else {
		if dir == "" {
			dir = "."
		}
		abs, _, e := ws.resolve(dir)
		if e != nil {
			return nil, e
		}
		ps, err := listFiles(abs, true, ".tf", ".tfvars")
		if err != nil {
			return nil, Errorf(CodeIO, "walk %s: %v", dir, err)
		}
		paths = ps
	}
	sort.Strings(paths)
	res := &Result{Success: true, Op: "fmt", DryRun: check, Files: []string{}, OrphanedReferences: []Ref{}, Warnings: []string{}}
	for _, p := range paths {
		raw, err := os.ReadFile(p)
		if err != nil {
			return nil, Errorf(CodeIO, "read %s: %v", p, err)
		}
		rel, _ := inside(ws.Root, p)
		eol := detectEOL(raw)
		src := normalizeEOL(raw)
		out := hclwrite.Format(src)
		if bytes.Equal(out, src) {
			continue
		}
		res.Files = append(res.Files, rel)
		res.UnifiedDiff += UnifiedDiff(rel, string(src), string(out))
		if !check {
			if err := os.WriteFile(p, applyEOL(out, eol), 0o644); err != nil {
				return nil, Errorf(CodeIO, "write %s: %v", rel, err)
			}
		}
	}
	res.LinesChanged = CountChangedLines(res.UnifiedDiff)
	formatted := len(res.Files) == 0
	if !check {
		formatted = true
	}
	res.Formatted = &formatted
	return res, nil
}
