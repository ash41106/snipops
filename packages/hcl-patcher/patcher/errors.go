// Package patcher implements comment-preserving, surgical edits of Terraform /
// HCL source files plus the static analyses (inspect, refs, validate, fmt)
// used by the SnipOps remediation pipeline.
//
// Edits are performed by splicing replacement text into the original source at
// the exact byte ranges reported by hclsyntax. hclwrite.Format is then applied
// only to the lines whose canonical formatting is affected by the edit (for
// example the "=" alignment group an attribute belongs to), so every other byte
// of the file - comments, blank lines, indentation, heredocs - is preserved.
package patcher

import (
	"fmt"
	"strings"

	"github.com/hashicorp/hcl/v2"
)

// Error codes reported in the JSON error envelope.
const (
	CodeUsage              = "usage_error"
	CodeIO                 = "io_error"
	CodeParse              = "parse_error"
	CodeBlockNotFound      = "block_not_found"
	CodeAmbiguousBlock     = "ambiguous_block"
	CodeAttributeNotFound  = "attribute_not_found"
	CodeAttributeExists    = "attribute_exists"
	CodeInvalidValue       = "invalid_value"
	CodeInvalidPath        = "invalid_path"
	CodePathOutsideRepo    = "path_outside_repo"
	CodeVerificationFailed = "verification_failed"
	CodeInternal           = "internal_error"
)

// Error is a structured, user-facing failure. It is serialised verbatim into
// the "error" member of the CLI's failure envelope.
type Error struct {
	Code        string       `json:"code"`
	Message     string       `json:"message"`
	File        string       `json:"file,omitempty"`
	Line        int          `json:"line,omitempty"`
	OpIndex     *int         `json:"op_index,omitempty"`
	Diagnostics []Diagnostic `json:"diagnostics,omitempty"`
}

func (e *Error) Error() string {
	var b strings.Builder
	b.WriteString(e.Code)
	b.WriteString(": ")
	b.WriteString(e.Message)
	if e.File != "" {
		b.WriteString(" (")
		b.WriteString(e.File)
		if e.Line > 0 {
			fmt.Fprintf(&b, ":%d", e.Line)
		}
		b.WriteString(")")
	}
	return b.String()
}

// Errorf builds an *Error with a formatted message.
func Errorf(code, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// withFile annotates the error with a display path (only if not already set).
func (e *Error) withFile(file string) *Error {
	if e.File == "" {
		e.File = file
	}
	return e
}

// AsError converts any error into an *Error, wrapping unknown errors as
// internal errors.
func AsError(err error) *Error {
	if err == nil {
		return nil
	}
	if pe, ok := err.(*Error); ok {
		return pe
	}
	return &Error{Code: CodeInternal, Message: err.Error()}
}

// Diagnostic is a JSON-friendly rendering of an hcl.Diagnostic or of a
// finding produced by the validator.
type Diagnostic struct {
	Severity string `json:"severity"`
	Summary  string `json:"summary"`
	Detail   string `json:"detail"`
	File     string `json:"file"`
	Line     int    `json:"line"`
	Column   int    `json:"column,omitempty"`
}

// convertDiagnostics renders hcl diagnostics using the given display path.
func convertDiagnostics(diags hcl.Diagnostics, display string) []Diagnostic {
	out := make([]Diagnostic, 0, len(diags))
	for _, d := range diags {
		sev := "error"
		if d.Severity == hcl.DiagWarning {
			sev = "warning"
		}
		dg := Diagnostic{Severity: sev, Summary: d.Summary, Detail: d.Detail, File: display}
		if d.Subject != nil {
			dg.Line = d.Subject.Start.Line
			dg.Column = d.Subject.Start.Column
		}
		out = append(out, dg)
	}
	return out
}

// parseError builds a parse_error from hcl diagnostics.
func parseError(diags hcl.Diagnostics, display string) *Error {
	conv := convertDiagnostics(diags, display)
	msg := "file contains HCL syntax errors"
	line := 0
	for _, d := range conv {
		if d.Severity == "error" {
			msg = fmt.Sprintf("HCL syntax error: %s", d.Summary)
			if d.Detail != "" {
				msg += ": " + d.Detail
			}
			line = d.Line
			break
		}
	}
	return &Error{Code: CodeParse, Message: msg, File: display, Line: line, Diagnostics: conv}
}
