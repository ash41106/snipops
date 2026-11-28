package patcher

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
	ctyjson "github.com/zclconf/go-cty/cty/json"
)

// AttrInfo describes one attribute.
type AttrInfo struct {
	Name          string          `json:"name"`
	File          string          `json:"file,omitempty"`
	Line          int             `json:"line"`
	EndLine       int             `json:"end_line"`
	RawExpression string          `json:"raw_expression"`
	Value         json.RawMessage `json:"value,omitempty"`
}

// BlockInfo describes one block.
type BlockInfo struct {
	Type            string      `json:"type"`
	Labels          []string    `json:"labels"`
	Address         string      `json:"address"`
	File            string      `json:"file"`
	StartLine       int         `json:"start_line"`
	EndLine         int         `json:"end_line"`
	Attributes      []AttrInfo  `json:"attributes"`
	Blocks          []BlockInfo `json:"blocks"`
	LeadingComments []string    `json:"leading_comments"`
}

func attrInfo(a *hclsyntax.Attribute, src []byte, rel string) AttrInfo {
	r := a.Expr.Range()
	ai := AttrInfo{
		Name: a.Name, Line: a.SrcRange.Start.Line, EndLine: a.SrcRange.End.Line,
		RawExpression: string(src[r.Start.Byte:r.End.Byte]),
	}
	if v, diags := a.Expr.Value(nil); !diags.HasErrors() && v.IsWhollyKnown() {
		if b, err := ctyjson.Marshal(v, v.Type()); err == nil {
			ai.Value = b
		}
	}
	return ai
}

func blockInfo(b *hclsyntax.Block, src []byte, rel string, top bool) BlockInfo {
	bi := BlockInfo{
		Type: b.Type, Labels: append([]string{}, b.Labels...), File: rel,
		StartLine: b.TypeRange.Start.Line, EndLine: b.CloseBraceRange.End.Line,
		Attributes: []AttrInfo{}, Blocks: []BlockInfo{}, LeadingComments: []string{},
	}
	if top {
		bi.Address = blockAddr(b.Type, b.Labels)
	} else {
		bi.Address = b.Type
	}
	for _, a := range sortedAttrs(b.Body) {
		bi.Attributes = append(bi.Attributes, attrInfo(a, src, rel))
	}
	for _, nb := range b.Body.Blocks {
		bi.Blocks = append(bi.Blocks, blockInfo(nb, src, rel, false))
	}
	ls := lineStart(src, b.TypeRange.Start.Byte)
	cs := commentStart(src, ls)
	if cs < ls {
		for _, l := range strings.Split(strings.TrimRight(string(src[cs:ls]), "\n"), "\n") {
			bi.LeadingComments = append(bi.LeadingComments, strings.TrimSpace(l))
		}
	}
	return bi
}

// Inspect lists blocks and top-level attributes of a file or directory.
func Inspect(root, file, dir string) (*Result, *Error) {
	ws, e := NewWorkspace(root)
	if e != nil {
		return nil, e
	}
	var paths []string
	switch {
	case file != "":
		abs, _, e := ws.resolve(file)
		if e != nil {
			return nil, e
		}
		paths = []string{abs}
	default:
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
	res := &Result{Success: true, Op: "inspect", Files: []string{}, OrphanedReferences: []Ref{}, Warnings: []string{}, Blocks: []BlockInfo{}, TopLevelAttributes: []AttrInfo{}}
	for _, p := range paths {
		raw, err := os.ReadFile(p)
		if err != nil {
			return nil, Errorf(CodeIO, "read %s: %v", p, err)
		}
		rel, _ := inside(ws.Root, p)
		src := normalizeEOL(raw)
		file, diags := hclsyntax.ParseConfig(src, rel, hcl.InitialPos)
		if diags.HasErrors() {
			return nil, parseError(diags, rel)
		}
		body := file.Body.(*hclsyntax.Body)
		res.Files = append(res.Files, rel)
		for _, a := range sortedAttrs(body) {
			ai := attrInfo(a, src, rel)
			ai.File = rel
			res.TopLevelAttributes = append(res.TopLevelAttributes, ai)
		}
		for _, b := range body.Blocks {
			res.Blocks = append(res.Blocks, blockInfo(b, src, rel, true))
		}
	}
	_ = filepath.Separator
	return res, nil
}
