package patcher

import (
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

// appendBlock inserts one new top-level block (op.Value, raw HCL, comments allowed) after the
// anchor block (op.BlockType + op.BlockLabels), or at the end of the file without an anchor.
// It refuses to create a second block with the same type and labels; an identical existing block
// is a no-op with a warning.
func (ws *Workspace) appendBlock(op Op) *Error {
	text := strings.TrimSpace(strings.ReplaceAll(op.Value, "\r\n", "\n"))
	if text == "" {
		return Errorf(CodeUsage, "append_block requires value (the HCL block)")
	}
	parsed, diags := hclsyntax.ParseConfig([]byte(text+"\n"), "<value>", hcl.InitialPos)
	if diags.HasErrors() {
		return parseError(diags, "<value>")
	}
	newBody := parsed.Body.(*hclsyntax.Body)
	if len(newBody.Blocks) != 1 || len(newBody.Attributes) != 0 {
		return Errorf(CodeUsage, "append_block value must hold exactly one block")
	}
	nb := newBody.Blocks[0]
	f, e := ws.load(op.File)
	if e != nil {
		return e
	}
	root, e := f.parse()
	if e != nil {
		return e
	}
	if existing, e2 := findBlock(root, nb.Type, nb.Labels); e2 == nil && existing != nil {
		r := existing.Range()
		if squash(string(f.cur[r.Start.Byte:r.End.Byte])) == squash(string(parsed.Bytes[nb.Range().Start.Byte:nb.Range().End.Byte])) {
			ws.warnings = append(ws.warnings, "block "+blockAddr(nb.Type, nb.Labels)+" already exists; no change")
			return nil
		}
		return Errorf(CodeAttributeExists, "block %s already exists with different content", blockAddr(nb.Type, nb.Labels)).withFile(f.rel)
	}
	src := f.cur
	at := len(src)
	if op.BlockType != "" {
		anchor, e := findBlock(root, op.BlockType, op.BlockLabels)
		if e != nil {
			return e.withFile(f.rel)
		}
		at = lineEndAfter(src, anchor.CloseBraceRange.End.Byte)
	}
	prefix := "\n"
	if at > 0 && src[at-1] != '\n' {
		prefix = "\n\n"
	}
	insert := prefix + text + "\n"
	if at < len(src) && !isBlankLine(src[at:lineEndAfter(src, at)]) {
		insert += "\n"
	}
	f.cur = splice(src, at, at, insert)
	return nil
}
