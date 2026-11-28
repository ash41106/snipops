package patcher

import (
	"sort"
	"strings"

	"github.com/hashicorp/hcl/v2/hclsyntax"
	"github.com/hashicorp/hcl/v2/hclwrite"
)

func squash(s string) string { return strings.Join(strings.Fields(s), "") }

// offsetOfLine returns the byte offset of the start of 1-based line n.
func offsetOfLine(src []byte, n int) int {
	off := 0
	for l := 1; l < n; l++ {
		i := strings.IndexByte(string(src[off:]), '\n')
		if i < 0 {
			return len(src)
		}
		off += i + 1
	}
	return off
}

func sortedAttrs(body *hclsyntax.Body) []*hclsyntax.Attribute {
	out := make([]*hclsyntax.Attribute, 0, len(body.Attributes))
	for _, a := range body.Attributes {
		out = append(out, a)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].SrcRange.Start.Byte < out[j].SrcRange.Start.Byte })
	return out
}

func (ws *Workspace) addAttribute(op Op) *Error {
	val, e := validateValue(op.Value)
	if e != nil {
		return e
	}
	segs, e := splitPath(op.Attr)
	if e != nil {
		return e
	}
	name, prefix := segs[len(segs)-1], segs[:len(segs)-1]
	f, e := ws.load(op.File)
	if e != nil {
		return e
	}
	locate := func() (*hclsyntax.Body, int, *Error) {
		first := name
		if len(prefix) > 0 {
			first = prefix[0]
		}
		b, _, d0, e := targetBody(f, op, first, op.After)
		if e != nil {
			return nil, 0, e
		}
		b, d, e := descend(b, prefix)
		if e != nil {
			return nil, 0, e.withFile(f.rel)
		}
		return b, d0 + d, nil
	}
	body, depth, e := locate()
	if e != nil {
		return e
	}
	src := f.cur
	if a, ok := body.Attributes[name]; ok {
		r := a.Expr.Range()
		if squash(string(src[r.Start.Byte:r.End.Byte])) == squash(val) {
			ws.warnings = append(ws.warnings, "attribute "+op.Attr+" already has the requested value; no change")
			return nil
		}
		if !op.Overwrite {
			return Errorf(CodeAttributeExists, "attribute %q already exists with a different value (use overwrite to replace)", op.Attr).withFile(f.rel)
		}
		f.cur = splice(src, r.Start.Byte, r.End.Byte, val)
		return nil
	}

	attrs := sortedAttrs(body)
	var at int
	var indent string
	switch {
	case op.After != "":
		a, ok := body.Attributes[op.After]
		if !ok {
			return Errorf(CodeAttributeNotFound, "anchor attribute %q not found", op.After).withFile(f.rel)
		}
		at = lineEndAfter(src, a.SrcRange.End.Byte)
		indent = lineIndent(src, a.SrcRange.Start.Byte)
	case len(attrs) > 0:
		a := attrs[len(attrs)-1]
		at = lineEndAfter(src, a.SrcRange.End.Byte)
		indent = lineIndent(src, a.SrcRange.Start.Byte)
	case depth == 0:
		at = len(src)
	default:
		if body.SrcRange.Start.Line == body.SrcRange.End.Line {
			return Errorf(CodeInvalidValue, "cannot add attribute to a single-line block").withFile(f.rel)
		}
		at = lineEndAfter(src, body.SrcRange.Start.Byte)
		indent = lineIndent(src, body.SrcRange.Start.Byte) + "  "
	}
	line := indent + name + " = " + val + "\n"
	if at == len(src) && (len(src) == 0 || src[len(src)-1] != '\n') {
		line = "\n" + strings.TrimSuffix(line, "\n")
	}
	f.cur = splice(src, at, at, line)

	// Re-align the "=" group the new attribute joined, exactly as
	// terraform fmt would; every other line is left untouched.
	body, depth, e = locate()
	if e != nil {
		return e
	}
	attrs = sortedAttrs(body)
	idx := -1
	for i, a := range attrs {
		if a.Name == name {
			idx = i
		}
	}
	if idx < 0 {
		return Errorf(CodeInternal, "inserted attribute not found after edit")
	}
	lo, hi := idx, idx
	for lo > 0 && attrs[lo-1].SrcRange.End.Line+1 == attrs[lo].SrcRange.Start.Line {
		lo--
	}
	for hi < len(attrs)-1 && attrs[hi].SrcRange.End.Line+1 == attrs[hi+1].SrcRange.Start.Line {
		hi++
	}
	s := offsetOfLine(f.cur, attrs[lo].SrcRange.Start.Line)
	t := offsetOfLine(f.cur, attrs[hi].SrcRange.End.Line+1)
	window := string(f.cur[s:t])
	if !strings.HasSuffix(window, "\n") {
		window += "\n"
	}
	wrapped := strings.Repeat("a {\n", depth) + window + strings.Repeat("}\n", depth)
	parts := strings.SplitAfter(string(hclwrite.Format([]byte(wrapped))), "\n")
	if parts[len(parts)-1] == "" {
		parts = parts[:len(parts)-1]
	}
	if len(parts) >= 2*depth {
		formatted := strings.Join(parts[depth:len(parts)-depth], "")
		if t == len(f.cur) && !strings.HasSuffix(string(f.cur), "\n") {
			formatted = strings.TrimSuffix(formatted, "\n")
		}
		f.cur = splice(f.cur, s, t, formatted)
	}
	return nil
}
