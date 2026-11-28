package patcher

import (
	"strconv"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
	"github.com/zclconf/go-cty/cty"
)

func splitPath(attr string) ([]string, *Error) {
	if strings.TrimSpace(attr) == "" {
		return nil, Errorf(CodeUsage, "attr is required")
	}
	segs := strings.Split(attr, ".")
	for _, s := range segs {
		if s == "" {
			return nil, Errorf(CodeInvalidPath, "invalid attribute path %q", attr)
		}
	}
	return segs, nil
}

// keyName returns the literal string of an object-constructor key.
func keyName(e hclsyntax.Expression) (string, bool) {
	v, diags := e.Value(nil)
	if diags.HasErrors() || v.IsNull() || !v.IsKnown() || v.Type() != cty.String {
		return "", false
	}
	return v.AsString(), true
}

// resolveValue walks segs from body (attributes, nested blocks, object keys,
// tuple indexes) and returns the source range of the addressed value.
func resolveValue(body *hclsyntax.Body, segs []string) (hcl.Range, *Error) {
	seg := segs[0]
	if a, ok := body.Attributes[seg]; ok {
		if len(segs) == 1 {
			return a.Expr.Range(), nil
		}
		return resolveInExpr(a.Expr, segs[1:], seg)
	}
	if len(segs) > 1 {
		var m []*hclsyntax.Block
		for _, b := range body.Blocks {
			if b.Type == seg {
				m = append(m, b)
			}
		}
		if len(m) > 1 {
			return hcl.Range{}, Errorf(CodeAmbiguousBlock, "nested block %q occurs %d times", seg, len(m))
		}
		if len(m) == 1 {
			return resolveValue(m[0].Body, segs[1:])
		}
	}
	return hcl.Range{}, Errorf(CodeAttributeNotFound, "attribute %q not found", seg)
}

func resolveInExpr(e hclsyntax.Expression, segs []string, trail string) (hcl.Range, *Error) {
	for {
		p, ok := e.(*hclsyntax.ParenthesesExpr)
		if !ok {
			break
		}
		e = p.Expression
	}
	seg := segs[0]
	var next hclsyntax.Expression
	switch x := e.(type) {
	case *hclsyntax.ObjectConsExpr:
		for _, it := range x.Items {
			if k, ok := keyName(it.KeyExpr); ok && k == seg {
				next = it.ValueExpr
				break
			}
		}
	case *hclsyntax.TupleConsExpr:
		if i, err := strconv.Atoi(seg); err == nil && i >= 0 && i < len(x.Exprs) {
			next = x.Exprs[i]
		}
	default:
		return hcl.Range{}, Errorf(CodeAttributeNotFound, "%q is not an object or list literal; cannot address %q", trail, seg)
	}
	if next == nil {
		return hcl.Range{}, Errorf(CodeAttributeNotFound, "key %q not found in %q", seg, trail)
	}
	if len(segs) == 1 {
		return next.Range(), nil
	}
	return resolveInExpr(next, segs[1:], trail+"."+seg)
}
