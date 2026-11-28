package patcher

import (
	"bytes"
	"strings"
)

func isBlankLine(l []byte) bool { return len(bytes.TrimSpace(l)) == 0 }

func isCommentLine(l []byte) bool {
	t := bytes.TrimSpace(l)
	return bytes.HasPrefix(t, []byte("#")) || bytes.HasPrefix(t, []byte("//")) ||
		(bytes.HasPrefix(t, []byte("/*")) && bytes.HasSuffix(t, []byte("*/")))
}

// prevLineStart returns the start offset of the line before the one starting
// at ls (ls must be > 0).
func prevLineStart(src []byte, ls int) int { return lineStart(src, ls-1) }

// commentStart extends ls upwards over directly attached comment lines
// (no blank line in between), including multi-line /* */ comments.
func commentStart(src []byte, ls int) int {
	for ls > 0 {
		ps := prevLineStart(src, ls)
		line := src[ps:ls]
		if isCommentLine(line) {
			ls = ps
			continue
		}
		t := bytes.TrimSpace(line)
		if bytes.HasSuffix(t, []byte("*/")) {
			// walk up to the opening "/*"
			cs := ps
			found := false
			for cs > 0 {
				if bytes.HasPrefix(bytes.TrimSpace(src[cs:lineEndAfter(src, cs)]), []byte("/*")) {
					found = true
					break
				}
				cs = prevLineStart(src, cs)
			}
			if !found && bytes.HasPrefix(bytes.TrimSpace(src[cs:lineEndAfter(src, cs)]), []byte("/*")) {
				found = true
			}
			if found {
				ls = cs
				continue
			}
		}
		break
	}
	return ls
}

// removalAddress returns the reference address of a removed block ("" when the
// block type cannot be referenced).
func removalAddress(typ string, labels []string) string {
	switch typ {
	case "resource", "data", "module", "variable":
		return blockAddr(typ, labels)
	}
	return ""
}

func (ws *Workspace) removeBlock(op Op) *Error {
	if op.BlockType == "" {
		return Errorf(CodeUsage, "remove_block requires block_type")
	}
	f, e := ws.load(op.File)
	if e != nil {
		return e
	}
	root, e := f.parse()
	if e != nil {
		return e
	}
	b, e := findBlock(root, op.BlockType, op.BlockLabels)
	if e != nil {
		return e.withFile(f.rel)
	}
	src := f.cur
	start := lineStart(src, b.TypeRange.Start.Byte)
	if len(bytes.TrimSpace(src[start:b.TypeRange.Start.Byte])) != 0 {
		start = b.TypeRange.Start.Byte
	} else {
		start = commentStart(src, start)
	}
	end := lineEndAfter(src, b.CloseBraceRange.End.Byte)

	prevBlank := start == 0 || isBlankLine(src[prevLineStart(src, start):start])
	if prevBlank {
		for end < len(src) {
			e2 := lineEndAfter(src, end)
			if !isBlankLine(src[end:e2]) {
				break
			}
			end = e2
		}
		if end == len(src) {
			for start > 0 {
				ps := prevLineStart(src, start)
				if !isBlankLine(src[ps:start]) {
					break
				}
				start = ps
			}
		}
	}
	f.cur = splice(src, start, end, "")
	if strings.TrimSpace(string(f.cur)) == "" {
		f.cur = nil
	}
	if a := removalAddress(b.Type, b.Labels); a != "" {
		ws.removed = append(ws.removed, a)
	} else {
		ws.warnings = append(ws.warnings, "block type "+b.Type+" cannot be referenced; orphan scan skipped")
	}
	return nil
}
