package patcher

import (
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

// validateValue checks that v parses as a single HCL expression.
func validateValue(v string) (string, *Error) {
	v = strings.TrimSpace(v)
	if v == "" {
		return "", Errorf(CodeInvalidValue, "value is empty")
	}
	if _, diags := hclsyntax.ParseExpression([]byte(v), "value", hcl.InitialPos); diags.HasErrors() {
		return "", Errorf(CodeInvalidValue, "value %q is not a valid HCL expression: %s: %s", v, diags[0].Summary, diags[0].Detail)
	}
	return v, nil
}

func (ws *Workspace) updateAttribute(op Op) *Error {
	val, e := validateValue(op.Value)
	if e != nil {
		return e
	}
	segs, e := splitPath(op.Attr)
	if e != nil {
		return e
	}
	f, e := ws.load(op.File)
	if e != nil {
		return e
	}
	body, _, _, e := targetBody(f, op, segs[0])
	if e != nil {
		return e
	}
	r, e := resolveValue(body, segs)
	if e != nil {
		return e.withFile(f.rel)
	}
	if string(f.cur[r.Start.Byte:r.End.Byte]) == val {
		ws.warnings = append(ws.warnings, "value of "+op.Attr+" already equals requested value; no change")
		return nil
	}
	f.cur = splice(f.cur, r.Start.Byte, r.End.Byte, val)
	return nil
}
