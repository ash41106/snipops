package patcher

import (
	"os"
	"path/filepath"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

// Op is one patch operation (flag mode builds one; JSON mode supplies many).
type Op struct {
	Op          string   `json:"op"`
	File        string   `json:"file"`
	BlockType   string   `json:"block_type"`
	BlockLabels []string `json:"block_labels"`
	Attr        string   `json:"attr"`
	Value       string   `json:"value"`
	After       string   `json:"after"`
	Overwrite   bool     `json:"overwrite"`
}

// srcFile is the in-memory state of one file during a batch.
type srcFile struct {
	abs, rel string
	eol      string
	mode     os.FileMode
	orig     []byte // LF-normalised original
	cur      []byte // LF-normalised current
}

// Workspace holds all pending edits of a batch; nothing touches disk until
// Finish is called with dryRun=false.
type Workspace struct {
	Root     string
	files    map[string]*srcFile
	order    []string
	removed  []string
	warnings []string
}

// NewWorkspace resolves the repo root.
func NewWorkspace(root string) (*Workspace, *Error) {
	if root == "" {
		root = "."
	}
	abs, err := filepath.Abs(root)
	if err != nil {
		return nil, Errorf(CodeIO, "resolve repo root: %v", err)
	}
	if ev, err := filepath.EvalSymlinks(abs); err == nil {
		abs = ev
	}
	if st, err := os.Stat(abs); err != nil || !st.IsDir() {
		return nil, Errorf(CodeIO, "repo root %q is not a directory", root)
	}
	return &Workspace{Root: abs, files: map[string]*srcFile{}}, nil
}

func inside(root, p string) (string, bool) {
	r, err := filepath.Rel(root, p)
	if err != nil || r == ".." || strings.HasPrefix(r, ".."+string(filepath.Separator)) || filepath.IsAbs(r) {
		return "", false
	}
	return filepath.ToSlash(r), true
}

// resolve maps a user path to (abs, display) and enforces containment.
func (ws *Workspace) resolve(p string) (string, string, *Error) {
	if p == "" {
		return "", "", Errorf(CodeUsage, "file path is required")
	}
	abs := p
	if !filepath.IsAbs(abs) {
		abs = filepath.Join(ws.Root, p)
	}
	abs = filepath.Clean(abs)
	rel, ok := inside(ws.Root, abs)
	// The root is stored symlink-resolved, so judge the target in the same form too: on
	// Windows an 8.3 short name (ASHPRE~1) would otherwise look like it is outside the root.
	if ev, err := filepath.EvalSymlinks(abs); err == nil {
		evRel, evOK := inside(ws.Root, ev)
		if !evOK {
			return "", "", Errorf(CodePathOutsideRepo, "path %q resolves outside repo root", p)
		}
		if !ok {
			abs, rel, ok = ev, evRel, true
		}
	}
	if !ok {
		return "", "", Errorf(CodePathOutsideRepo, "path %q is outside repo root", p)
	}
	return abs, rel, nil
}

func (ws *Workspace) load(p string) (*srcFile, *Error) {
	abs, rel, e := ws.resolve(p)
	if e != nil {
		return nil, e
	}
	if f, ok := ws.files[abs]; ok {
		return f, nil
	}
	raw, err := os.ReadFile(abs)
	if err != nil {
		return nil, Errorf(CodeIO, "read %s: %v", rel, err)
	}
	mode := os.FileMode(0o644)
	if st, err := os.Stat(abs); err == nil {
		mode = st.Mode().Perm()
	}
	n := normalizeEOL(raw)
	f := &srcFile{abs: abs, rel: rel, eol: detectEOL(raw), mode: mode, orig: n, cur: n}
	ws.files[abs] = f
	ws.order = append(ws.order, abs)
	return f, nil
}

// parse parses the current content of the file.
func (f *srcFile) parse() (*hclsyntax.Body, *Error) {
	file, diags := hclsyntax.ParseConfig(f.cur, f.rel, hcl.InitialPos)
	if diags.HasErrors() {
		return nil, parseError(diags, f.rel)
	}
	return file.Body.(*hclsyntax.Body), nil
}

// blockAddr renders the Terraform address of a top-level block.
func blockAddr(typ string, labels []string) string {
	j := strings.Join(labels, ".")
	switch typ {
	case "resource":
		return j
	case "data":
		return "data." + j
	case "module":
		return "module." + j
	case "variable":
		return "var." + j
	case "output":
		return "output." + j
	case "locals":
		return "locals"
	}
	if j == "" {
		return typ
	}
	return typ + "." + j
}

func labelsEqual(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// findBlock selects the single block of body matching type/labels. When
// several match (e.g. multiple locals blocks) the candidates are narrowed to
// those declaring one of the attribute names in `has`.
func findBlock(body *hclsyntax.Body, typ string, labels []string, has ...string) (*hclsyntax.Block, *Error) {
	var m []*hclsyntax.Block
	for _, b := range body.Blocks {
		if b.Type == typ && labelsEqual(b.Labels, labels) {
			m = append(m, b)
		}
	}
	addr := typ
	if len(labels) > 0 {
		addr += " \"" + strings.Join(labels, "\" \"") + "\""
	}
	if len(m) == 0 {
		return nil, Errorf(CodeBlockNotFound, "block %s not found", addr)
	}
	if len(m) > 1 {
		var n []*hclsyntax.Block
		for _, b := range m {
			for _, h := range has {
				if h == "" {
					continue
				}
				if _, ok := b.Body.Attributes[h]; ok {
					n = append(n, b)
					break
				}
			}
		}
		if len(n) == 1 {
			return n[0], nil
		}
		return nil, Errorf(CodeAmbiguousBlock, "block %s matches %d blocks", addr, len(m))
	}
	return m[0], nil
}

// descend walks nested single blocks named by segs from body.
func descend(body *hclsyntax.Body, segs []string) (*hclsyntax.Body, int, *Error) {
	depth := 0
	for _, s := range segs {
		var m []*hclsyntax.Block
		for _, b := range body.Blocks {
			if b.Type == s {
				m = append(m, b)
			}
		}
		if len(m) == 0 {
			return nil, 0, Errorf(CodeBlockNotFound, "nested block %q not found", s)
		}
		if len(m) > 1 {
			return nil, 0, Errorf(CodeAmbiguousBlock, "nested block %q occurs %d times", s, len(m))
		}
		body = m[0].Body
		depth++
	}
	return body, depth, nil
}

// targetBody resolves the op's block (or the file's top level) to a body and
// its nesting depth.
func targetBody(f *srcFile, op Op, has ...string) (*hclsyntax.Body, *hclsyntax.Block, int, *Error) {
	root, e := f.parse()
	if e != nil {
		return nil, nil, 0, e
	}
	if op.BlockType == "" {
		return root, nil, 0, nil
	}
	b, e := findBlock(root, op.BlockType, op.BlockLabels, has...)
	if e != nil {
		return nil, nil, 0, e.withFile(f.rel)
	}
	return b.Body, b, 1, nil
}
