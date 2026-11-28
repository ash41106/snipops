package patcher

import (
	"fmt"
	"os"
	"sort"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

type vfile struct {
	rel  string
	body *hclsyntax.Body
}

// Validate performs an offline structural check of one module directory.
func Validate(root, dir string) (*Result, *Error) {
	ws, e := NewWorkspace(root)
	if e != nil {
		return nil, e
	}
	if dir == "" {
		dir = "."
	}
	abs, _, e := ws.resolve(dir)
	if e != nil {
		return nil, e
	}
	paths, err := listFiles(abs, false, ".tf")
	if err != nil {
		return nil, Errorf(CodeIO, "read %s: %v", dir, err)
	}
	sort.Strings(paths)
	diags := []Diagnostic{}
	add := func(sev, sum, det, file string, line int) {
		diags = append(diags, Diagnostic{Severity: sev, Summary: sum, Detail: det, File: file, Line: line})
	}
	var files []vfile
	for _, p := range paths {
		raw, err := os.ReadFile(p)
		if err != nil {
			return nil, Errorf(CodeIO, "read %s: %v", p, err)
		}
		rel, _ := inside(ws.Root, p)
		f, d := hclsyntax.ParseConfig(normalizeEOL(raw), rel, hcl.InitialPos)
		if d.HasErrors() {
			diags = append(diags, convertDiagnostics(d, rel)...)
			continue
		}
		files = append(files, vfile{rel, f.Body.(*hclsyntax.Body)})
	}

	decl := map[string]map[string]bool{"var": {}, "local": {}, "module": {}, "data": {}, "resource": {}, "output": {}}
	declare := func(kind, key, label, file string, line int) {
		if decl[kind][key] {
			add("error", "Duplicate "+label, fmt.Sprintf("%s %q is declared more than once", label, key), file, line)
		}
		decl[kind][key] = true
	}
	for _, vf := range files {
		for _, b := range vf.body.Blocks {
			line := b.TypeRange.Start.Line
			n := len(b.Labels)
			switch {
			case b.Type == "resource" && n == 2:
				declare("resource", blockAddr(b.Type, b.Labels), "resource", vf.rel, line)
			case b.Type == "data" && n == 2:
				declare("data", b.Labels[0]+"."+b.Labels[1], "data source", vf.rel, line)
			case b.Type == "module" && n == 1:
				declare("module", b.Labels[0], "module", vf.rel, line)
			case b.Type == "variable" && n == 1:
				declare("var", b.Labels[0], "variable", vf.rel, line)
			case b.Type == "output" && n == 1:
				declare("output", b.Labels[0], "output", vf.rel, line)
			case b.Type == "locals":
				for _, a := range sortedAttrs(b.Body) {
					declare("local", a.Name, "local value", vf.rel, a.SrcRange.Start.Line)
				}
			}
		}
	}

	for _, vf := range files {
		scoped := map[string]bool{}
		hclsyntax.VisitAll(vf.body, func(n hclsyntax.Node) hcl.Diagnostics {
			switch x := n.(type) {
			case *hclsyntax.ForExpr:
				scoped[x.KeyVar] = true
				scoped[x.ValVar] = true
			case *hclsyntax.Block:
				if x.Type == "dynamic" && len(x.Labels) == 1 {
					scoped[x.Labels[0]] = true
					if it, ok := x.Body.Attributes["iterator"]; ok {
						if t, d := hcl.AbsTraversalForExpr(it.Expr); !d.HasErrors() && len(t) == 1 {
							scoped[t.RootName()] = true
						}
					}
				}
			}
			return nil
		})
		var check func(n hclsyntax.Node) hcl.Diagnostics
		check = func(n hclsyntax.Node) hcl.Diagnostics {
			st, ok := n.(*hclsyntax.ScopeTraversalExpr)
			if !ok {
				return nil
			}
			t := st.Traversal
			root := t.RootName()
			attr := func(i int) string {
				if i < len(t) {
					if a, ok := t[i].(hcl.TraverseAttr); ok {
						return a.Name
					}
				}
				return ""
			}
			line := st.SrcRange.Start.Line
			missing := func(kind, what string) {
				add("error", "Reference to undeclared "+kind, fmt.Sprintf("%s is not declared in this module", what), vf.rel, line)
			}
			switch root {
			case "path", "terraform", "each", "count", "self", "ephemeral":
			case "var":
				if a := attr(1); a != "" && !decl["var"][a] {
					missing("input variable", "var."+a)
				}
			case "local":
				if a := attr(1); a != "" && !decl["local"][a] {
					missing("local value", "local."+a)
				}
			case "module":
				if a := attr(1); a != "" && !decl["module"][a] {
					missing("module", "module."+a)
				}
			case "data":
				if a, b := attr(1), attr(2); a != "" && b != "" && !decl["data"][a+"."+b] {
					missing("data source", "data."+a+"."+b)
				}
			default:
				if scoped[root] {
					break
				}
				if a := attr(1); a != "" && !decl["resource"][root+"."+a] {
					missing("resource", root+"."+a)
				}
			}
			return nil
		}
		for _, b := range vf.body.Blocks {
			switch b.Type {
			case "terraform", "moved", "import", "removed", "provider":
				continue
			}
			for _, a := range sortedAttrs(b.Body) {
				skipAttr(b.Type, a.Name, func() { hclsyntax.VisitAll(a.Expr, check) })
			}
			walkNested(b.Body, check)
		}
	}
	valid := true
	for _, d := range diags {
		if d.Severity == "error" {
			valid = false
		}
	}
	return &Result{Success: valid, Op: "validate", Files: []string{}, OrphanedReferences: []Ref{}, Warnings: []string{}, Valid: &valid, Diagnostics: diags}, nil
}

func skipAttr(blockType, name string, f func()) {
	if (blockType == "variable" && name == "type") || name == "ignore_changes" || name == "provider" || name == "providers" {
		return
	}
	f()
}

func walkNested(body *hclsyntax.Body, check func(hclsyntax.Node) hcl.Diagnostics) {
	for _, nb := range body.Blocks {
		for _, a := range sortedAttrs(nb.Body) {
			skipAttr(nb.Type, a.Name, func() { hclsyntax.VisitAll(a.Expr, check) })
		}
		walkNested(nb.Body, check)
	}
}
