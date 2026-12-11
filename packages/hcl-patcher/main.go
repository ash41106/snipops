// Command hcl-patcher applies comment-preserving edits to Terraform files and
// answers structural questions about them. Stdout carries exactly one JSON
// document; diagnostics and logs go to stderr.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/ash41106/snipops/packages/hcl-patcher/patcher"
)

const (
	exitOK       = 0
	exitFail     = 1
	exitUsage    = 2
	exitUnformat = 3
)

func emit(v any) {
	enc := json.NewEncoder(os.Stdout)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(v)
}

type failure struct {
	Success bool           `json:"success"`
	Error   *patcher.Error `json:"error"`
}

func fail(e *patcher.Error) int {
	emit(failure{Success: false, Error: e})
	fmt.Fprintln(os.Stderr, e.Error())
	if e.Code == patcher.CodeUsage {
		return exitUsage
	}
	return exitFail
}

func main() { os.Exit(run(os.Args[1:], os.Stdin)) }

func run(args []string, stdin io.Reader) int {
	opName := ""
	if len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		opName, args = args[0], args[1:]
	}
	fs := flag.NewFlagSet("hcl-patcher", flag.ContinueOnError)
	fs.SetOutput(os.Stderr)
	var (
		useStdin  = fs.Bool("stdin", false, "read a JSON batch request from stdin")
		op        = fs.String("op", opName, "update_attribute|add_attribute|remove_block|append_block|inspect|fmt|validate|refs")
		file      = fs.String("file", "", "target file (relative to --repo-root)")
		dir       = fs.String("dir", "", "target directory (inspect, fmt, validate, refs)")
		blockType = fs.String("block-type", "", "resource|module|data|locals|variable|output|\"\" (top-level attributes)")
		labels    = fs.String("block-labels", "", "comma separated block labels")
		resType   = fs.String("resource-type", "", "shorthand: resource type label")
		resName   = fs.String("resource-name", "", "shorthand: resource name label")
		attr      = fs.String("attr", "", "attribute path, dotted for nested blocks / object keys")
		value     = fs.String("value", "", "HCL expression for the new value")
		after     = fs.String("after", "", "add_attribute: place after this sibling attribute")
		overwrite = fs.Bool("overwrite", false, "add_attribute: replace an existing different value")
		dryRun    = fs.Bool("dry-run", true, "compute the diff without writing (default true; pass --dry-run=false to write)")
		repoRoot  = fs.String("repo-root", ".", "repository root; all paths must stay inside it")
		check     = fs.Bool("check", false, "fmt: report only, do not write")
		address   = fs.String("address", "", "refs: address such as aws_nat_gateway.legacy or module.vpc")
	)
	if err := fs.Parse(args); err != nil {
		return exitUsage
	}

	if *useStdin {
		data, err := io.ReadAll(stdin)
		if err != nil {
			return fail(patcher.Errorf(patcher.CodeIO, "read stdin: %v", err))
		}
		var req patcher.Request
		if err := json.Unmarshal(data, &req); err != nil {
			return fail(patcher.Errorf(patcher.CodeUsage, "invalid JSON request: %v", err))
		}
		res, e := patcher.Run(req)
		if e != nil {
			return fail(e)
		}
		emit(res)
		return exitOK
	}

	switch *op {
	case "update_attribute", "add_attribute", "remove_block", "append_block":
		bt := *blockType
		var ls []string
		if *labels != "" {
			ls = strings.Split(*labels, ",")
		}
		if *resType != "" || *resName != "" {
			if bt == "" {
				bt = "resource"
			}
			ls = append([]string{*resType, *resName}, ls...)
		}
		res, e := patcher.Run(patcher.Request{
			RepoRoot: *repoRoot, DryRun: dryRun,
			Ops: []patcher.Op{{Op: *op, File: *file, BlockType: bt, BlockLabels: ls, Attr: *attr, Value: *value, After: *after, Overwrite: *overwrite}},
		})
		if e != nil {
			return fail(e)
		}
		emit(res)
	case "inspect":
		res, e := patcher.Inspect(*repoRoot, *file, *dir)
		if e != nil {
			return fail(e)
		}
		emit(res)
	case "fmt":
		res, e := patcher.Fmt(*repoRoot, *file, *dir, *check)
		if e != nil {
			return fail(e)
		}
		if *check && res.Formatted != nil && !*res.Formatted {
			res.Success = false
			res.Error = patcher.Errorf("unformatted", "%d file(s) are not formatted", len(res.Files))
			emit(res)
			return exitUnformat
		}
		emit(res)
	case "validate":
		d := *dir
		if d == "" {
			d = *file
		}
		res, e := patcher.Validate(*repoRoot, d)
		if e != nil {
			return fail(e)
		}
		emit(res)
		if !res.Success {
			return exitFail
		}
	case "refs":
		d := *dir
		if d == "" {
			d = *repoRoot
		}
		res, e := patcher.FindRefs(d, *address)
		if e != nil {
			return fail(e)
		}
		emit(res)
	case "":
		return fail(patcher.Errorf(patcher.CodeUsage, "--op or --stdin is required"))
	default:
		return fail(patcher.Errorf(patcher.CodeUsage, "unknown op %q", *op))
	}
	return exitOK
}
