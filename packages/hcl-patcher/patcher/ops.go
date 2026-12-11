package patcher

import (
	"bytes"
	"os"
	"sort"
)

// Request is the JSON-mode envelope.
type Request struct {
	RepoRoot string `json:"repo_root"`
	DryRun   *bool  `json:"dry_run"`
	Ops      []Op   `json:"ops"`
}

// Result is the success envelope for every command.
type Result struct {
	Success            bool     `json:"success"`
	Op                 string   `json:"op"`
	FilePath           string   `json:"file_path,omitempty"`
	Files              []string `json:"files"`
	UnifiedDiff        string   `json:"unified_diff"`
	LinesChanged       int      `json:"lines_changed"`
	OrphanedReferences []Ref    `json:"orphaned_references"`
	Warnings           []string `json:"warnings"`
	DryRun             bool     `json:"dry_run"`

	References []Ref `json:"references,omitempty"` // refs command
	// inspect / fmt / validate extras
	Blocks             []BlockInfo  `json:"blocks,omitempty"`
	TopLevelAttributes []AttrInfo   `json:"top_level_attributes,omitempty"`
	Formatted          *bool        `json:"formatted,omitempty"`
	Valid              *bool        `json:"valid,omitempty"`
	Diagnostics        []Diagnostic `json:"diagnostics,omitempty"`
	Error              *Error       `json:"error,omitempty"`
}

// Apply runs one op against the workspace.
func (ws *Workspace) Apply(op Op) *Error {
	switch op.Op {
	case "update_attribute":
		return ws.updateAttribute(op)
	case "add_attribute":
		return ws.addAttribute(op)
	case "remove_block":
		return ws.removeBlock(op)
	case "append_block":
		return ws.appendBlock(op)
	case "":
		return Errorf(CodeUsage, "op is required")
	}
	return Errorf(CodeUsage, "unknown op %q", op.Op)
}

// Run executes a whole request atomically: every op is applied in memory and
// files are only written when all succeed and dry-run is off.
func Run(req Request) (*Result, *Error) {
	if len(req.Ops) == 0 {
		return nil, Errorf(CodeUsage, "no ops supplied")
	}
	ws, e := NewWorkspace(req.RepoRoot)
	if e != nil {
		return nil, e
	}
	for i, op := range req.Ops {
		if e := ws.Apply(op); e != nil {
			idx := i
			e.OpIndex = &idx
			return nil, e
		}
	}
	name := req.Ops[0].Op
	if len(req.Ops) > 1 {
		name = "batch"
	}
	dry := req.DryRun == nil || *req.DryRun
	return ws.Finish(name, dry)
}

// Finish verifies, diffs and (unless dryRun) writes all changed files.
func (ws *Workspace) Finish(opName string, dryRun bool) (*Result, *Error) {
	res := &Result{Success: true, Op: opName, DryRun: dryRun, Files: []string{}, OrphanedReferences: []Ref{}}
	var changed []*srcFile
	for _, abs := range ws.order {
		f := ws.files[abs]
		if bytes.Equal(f.cur, f.orig) {
			continue
		}
		if _, e := f.parse(); e != nil {
			return nil, e
		}
		changed = append(changed, f)
	}
	sort.Slice(changed, func(i, j int) bool { return changed[i].rel < changed[j].rel })
	for _, f := range changed {
		res.Files = append(res.Files, f.rel)
		res.UnifiedDiff += UnifiedDiff(f.rel, string(f.orig), string(f.cur))
	}
	res.LinesChanged = CountChangedLines(res.UnifiedDiff)
	if len(res.Files) > 0 {
		res.FilePath = res.Files[0]
	} else {
		for _, abs := range ws.order {
			res.FilePath = ws.files[abs].rel
			break
		}
	}
	seen := map[string]bool{}
	for _, a := range ws.removed {
		if seen[a] {
			continue
		}
		seen[a] = true
		refs, warns := ws.ScanRefs(a)
		res.OrphanedReferences = append(res.OrphanedReferences, refs...)
		ws.warnings = append(ws.warnings, warns...)
	}
	res.Warnings = nonNil(ws.warnings)
	if dryRun || len(changed) == 0 {
		return res, nil
	}
	var tmps []string
	cleanup := func() {
		for _, t := range tmps {
			os.Remove(t)
		}
	}
	for _, f := range changed {
		t := f.abs + ".snipops.tmp"
		if err := os.WriteFile(t, applyEOL(f.cur, f.eol), f.mode); err != nil {
			cleanup()
			return nil, Errorf(CodeIO, "write %s: %v", f.rel, err)
		}
		tmps = append(tmps, t)
	}
	for i, f := range changed {
		if err := os.Rename(tmps[i], f.abs); err != nil {
			cleanup()
			return nil, Errorf(CodeIO, "replace %s: %v", f.rel, err)
		}
	}
	return res, nil
}
