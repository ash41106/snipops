package patcher

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

// Ref is one traversal that refers to an address.
type Ref struct {
	File       string `json:"file"`
	Line       int    `json:"line"`
	Column     int    `json:"column"`
	Expression string `json:"expression"`
	Address    string `json:"address"`
	Block      string `json:"block"`
}

func skipDir(name string) bool {
	return name == ".terraform" || name == ".git" || name == "node_modules"
}

// listFiles returns files under dir with one of the extensions, skipping
// .terraform and friends. recursive=false lists only dir itself.
func listFiles(dir string, recursive bool, exts ...string) ([]string, error) {
	var out []string
	err := filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			if p != dir && (skipDir(d.Name()) || !recursive) {
				return filepath.SkipDir
			}
			return nil
		}
		for _, e := range exts {
			if strings.HasSuffix(d.Name(), e) {
				out = append(out, p)
				break
			}
		}
		return nil
	})
	return out, err
}

func addrParts(a string) []string { return strings.Split(strings.TrimSpace(a), ".") }

// matchTraversal reports whether t starts with the address parts.
func matchTraversal(t hcl.Traversal, parts []string) bool {
	if len(t) < len(parts) {
		return false
	}
	for i, p := range parts {
		switch s := t[i].(type) {
		case hcl.TraverseRoot:
			if i != 0 || s.Name != p {
				return false
			}
		case hcl.TraverseAttr:
			if s.Name != p {
				return false
			}
		default:
			return false
		}
	}
	return true
}

// refsInBody finds traversals to addr within one parsed file.
func refsInBody(body *hclsyntax.Body, src []byte, rel, addr string) []Ref {
	parts := addrParts(addr)
	var out []Ref
	visit := func(block string) hclsyntax.VisitFunc {
		return func(n hclsyntax.Node) hcl.Diagnostics {
			if st, ok := n.(*hclsyntax.ScopeTraversalExpr); ok && matchTraversal(st.Traversal, parts) {
				r := st.SrcRange
				out = append(out, Ref{
					File: rel, Line: r.Start.Line, Column: r.Start.Column,
					Expression: string(src[r.Start.Byte:r.End.Byte]), Address: addr, Block: block,
				})
			}
			return nil
		}
	}
	for _, a := range body.Attributes {
		hclsyntax.VisitAll(a.Expr, visit(""))
	}
	for _, b := range body.Blocks {
		hclsyntax.VisitAll(b.Body, visit(blockAddr(b.Type, b.Labels)))
	}
	return out
}

// ScanRefs scans every .tf file under the workspace root (honouring pending
// in-memory edits) for traversals to addr.
func (ws *Workspace) ScanRefs(addr string) ([]Ref, []string) {
	files, err := listFiles(ws.Root, true, ".tf")
	var warns []string
	if err != nil {
		warns = append(warns, "walk error: "+err.Error())
	}
	out := []Ref{}
	for _, p := range files {
		var content []byte
		if f, ok := ws.files[p]; ok {
			content = f.cur
		} else {
			raw, err := os.ReadFile(p)
			if err != nil {
				warns = append(warns, "cannot read "+p+": "+err.Error())
				continue
			}
			content = normalizeEOL(raw)
		}
		rel, _ := inside(ws.Root, p)
		file, diags := hclsyntax.ParseConfig(content, rel, hcl.InitialPos)
		if diags.HasErrors() {
			warns = append(warns, "skipped unparsable file "+rel+" during reference scan")
			continue
		}
		out = append(out, refsInBody(file.Body.(*hclsyntax.Body), content, rel, addr)...)
	}
	return out, warns
}

// FindRefs implements the `refs` command.
func FindRefs(dir, addr string) (*Result, *Error) {
	if strings.TrimSpace(addr) == "" {
		return nil, Errorf(CodeUsage, "--address is required")
	}
	ws, e := NewWorkspace(dir)
	if e != nil {
		return nil, e
	}
	refs, warns := ws.ScanRefs(addr)
	return &Result{Success: true, Op: "refs", Files: []string{}, References: refs, OrphanedReferences: []Ref{}, Warnings: nonNil(warns)}, nil
}

func nonNil(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}
