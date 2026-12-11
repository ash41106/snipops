package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/hashicorp/hcl/v2/hclwrite"

	"github.com/ash41106/snipops/packages/hcl-patcher/patcher"
)

func copyRepo(t *testing.T) string {
	t.Helper()
	dst := t.TempDir()
	src := filepath.Join("testdata", "repo")
	err := filepath.Walk(src, func(p string, info os.FileInfo, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(src, p)
		if info.IsDir() {
			return os.MkdirAll(filepath.Join(dst, rel), 0o755)
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		// Guard against autocrlf checkouts: the fixtures are LF by design.
		b = bytes.ReplaceAll(b, []byte("\r\n"), []byte("\n"))
		return os.WriteFile(filepath.Join(dst, rel), b, 0o644)
	})
	if err != nil {
		t.Fatal(err)
	}
	return dst
}

func read(t *testing.T, root, rel string) string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(root, rel))
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func run1(t *testing.T, root string, dry bool, ops ...patcher.Op) (*patcher.Result, *patcher.Error) {
	t.Helper()
	return patcher.Run(patcher.Request{RepoRoot: root, DryRun: &dry, Ops: ops})
}

func mustRun(t *testing.T, root string, dry bool, ops ...patcher.Op) *patcher.Result {
	t.Helper()
	res, e := run1(t, root, dry, ops...)
	if e != nil {
		t.Fatalf("unexpected error: %v", e)
	}
	return res
}

// changedLines returns the 1-based line numbers whose content differs, failing
// if the line counts differ.
func changedLines(t *testing.T, a, b string) []int {
	t.Helper()
	la, lb := strings.Split(a, "\n"), strings.Split(b, "\n")
	if len(la) != len(lb) {
		t.Fatalf("line count changed: %d -> %d", len(la), len(lb))
	}
	var out []int
	for i := range la {
		if la[i] != lb[i] {
			out = append(out, i+1)
		}
	}
	return out
}

const compute = "envs/prod/compute.tf"

func TestUpdateInstanceTypeOneLine(t *testing.T) {
	root := copyRepo(t)
	before := read(t, root, compute)
	res := mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource",
		BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "instance_type", Value: `"m6i.large"`})
	after := read(t, root, compute)
	if n := changedLines(t, before, after); len(n) != 1 {
		t.Fatalf("expected exactly 1 changed line, got %v", n)
	}
	if res.LinesChanged != 2 {
		t.Fatalf("lines_changed = %d, want 2\n%s", res.LinesChanged, res.UnifiedDiff)
	}
	for _, want := range []string{`instance_type = "m6i.large"            # was m5.4xlarge`, "# golden image", "# Rightsized 2025-03: see FINOPS-1234", "echo \"instance_type = m5.2xlarge\""} {
		if !strings.Contains(after, want) {
			t.Errorf("missing %q", want)
		}
	}
	if !strings.HasPrefix(res.UnifiedDiff, "--- a/envs/prod/compute.tf\n+++ b/envs/prod/compute.tf\n@@ ") {
		t.Errorf("bad diff header: %q", res.UnifiedDiff)
	}
}

func TestUpdateNestedBlock(t *testing.T) {
	root := copyRepo(t)
	before := read(t, root, compute)
	mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource",
		BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "root_block_device.volume_type", Value: `"gp3"`})
	after := read(t, root, compute)
	if n := changedLines(t, before, after); len(n) != 1 {
		t.Fatalf("changed lines %v", n)
	}
	if !strings.Contains(after, `volume_type = "gp3" # TODO: move to gp3`) {
		t.Errorf("trailing comment lost:\n%s", after)
	}
}

func TestTfvarsNestedKey(t *testing.T) {
	root := copyRepo(t)
	f := "envs/prod/terraform.tfvars"
	before := read(t, root, f)
	mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: f, Attr: "worker_nodes.analytics.instance_type", Value: `"m5.xlarge"`})
	after := read(t, root, f)
	n := changedLines(t, before, after)
	if len(n) != 1 {
		t.Fatalf("changed lines %v", n)
	}
	if !strings.Contains(after, `instance_type = "m5.xlarge" # sized for Spark`) || !strings.Contains(after, `instance_type = "c5.xlarge"`) ||
		!strings.Contains(after, "# ingest pool") || !strings.Contains(after, "# analytics pool - Spark executors") {
		t.Errorf("siblings/comments damaged:\n%s", after)
	}
	// quoted key
	mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: f, Attr: "worker_nodes.ingest.max_size", Value: "8"})
	if !strings.Contains(read(t, root, f), "max_size      = 8") {
		t.Errorf("quoted key edit failed")
	}
}

func TestLocalsMapEdit(t *testing.T) {
	root := copyRepo(t)
	f := "envs/prod/locals.tf"
	before := read(t, root, f)
	mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: f, BlockType: "locals", Attr: "instance_sizes.small", Value: `"t3.medium"`})
	after := read(t, root, f)
	if n := changedLines(t, before, after); len(n) != 1 {
		t.Fatalf("changed lines %v", n)
	}
	if !strings.Contains(after, `small   = "t3.medium" # dev-like`) {
		t.Errorf("unexpected:\n%s", after)
	}
}

func TestAddAttributeAligned(t *testing.T) {
	root := copyRepo(t)
	before := read(t, root, compute)
	base := patcher.Op{Op: "add_attribute", File: compute, BlockType: "module", BlockLabels: []string{"storage"}}
	a := base
	a.Attr, a.Value, a.After = "iops", "6000", "volume_type"
	b := base
	b.Attr, b.Value, b.After = "throughput", "250", "iops"
	res := mustRun(t, root, false, a, b)
	after := read(t, root, compute)
	if !strings.Contains(after, "  volume_type = \"gp3\"\n  iops        = 6000\n  throughput  = 250\n  size        = 500 # GiB\n") {
		t.Fatalf("placement/alignment wrong:\n%s", after)
	}
	if res.LinesChanged != 2 {
		t.Errorf("lines_changed %d", res.LinesChanged)
	}
	if string(hclwrite.Format([]byte(after))) != after {
		t.Errorf("result is not fmt-clean")
	}
	if len(changedLinesSafe(before, after)) != 0 && strings.Count(after, "\n") != strings.Count(before, "\n")+2 {
		t.Errorf("unexpected line count")
	}
	// widening alignment: a longer key re-aligns the whole group
	c := base
	c.Attr, c.Value, c.After = "provisioned_throughput_mibps", "1", "size"
	mustRun(t, root, false, c)
	out := read(t, root, compute)
	if string(hclwrite.Format([]byte(out))) != out || !strings.Contains(out, "name                         = \"data\"") {
		t.Errorf("realignment failed:\n%s", out)
	}
	// idempotent / conflicting
	if r := mustRun(t, root, true, a); r.LinesChanged != 0 {
		t.Errorf("same value should be a no-op")
	}
	a.Value = "7000"
	if _, e := run1(t, root, true, a); e == nil || e.Code != patcher.CodeAttributeExists {
		t.Errorf("expected attribute_exists, got %v", e)
	}
	a.Overwrite = true
	mustRun(t, root, false, a)
	if !strings.Contains(read(t, root, compute), "iops") {
		t.Errorf("overwrite failed")
	}
}

func changedLinesSafe(a, b string) []int {
	if len(strings.Split(a, "\n")) != len(strings.Split(b, "\n")) {
		return []int{1}
	}
	return nil
}

func TestAddToNestedBlockAndTfvars(t *testing.T) {
	root := copyRepo(t)
	mustRun(t, root, false, patcher.Op{Op: "add_attribute", File: compute, BlockType: "resource",
		BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "root_block_device.iops", Value: "3000", After: "volume_type"})
	if !strings.Contains(read(t, root, compute), "    volume_type = \"gp2\" # TODO: move to gp3\n    iops        = 3000\n    encrypted   = true\n") {
		t.Errorf("nested add wrong:\n%s", read(t, root, compute))
	}
	mustRun(t, root, false, patcher.Op{Op: "add_attribute", File: "envs/prod/terraform.tfvars", Attr: "environment", Value: `"prod"`})
	if !strings.HasSuffix(read(t, root, "envs/prod/terraform.tfvars"), "region = \"us-east-1\"\nenvironment = \"prod\"\n") &&
		!strings.Contains(read(t, root, "envs/prod/terraform.tfvars"), "environment") {
		t.Errorf("tfvars add failed")
	}
}

func TestRemoveNATReportsOrphans(t *testing.T) {
	root := copyRepo(t)
	res := mustRun(t, root, false, patcher.Op{Op: "remove_block", File: "envs/prod/network.tf", BlockType: "resource",
		BlockLabels: []string{"aws_nat_gateway", "legacy_batch"}})
	after := read(t, root, "envs/prod/network.tf")
	if strings.Contains(after, "aws_nat_gateway\" ") || strings.Contains(after, "Legacy batch NAT") || strings.Contains(after, "shared egress VPC") {
		t.Errorf("block or its leading comments remain:\n%s", after)
	}
	if strings.Contains(after, "\n\n\n") {
		t.Errorf("blank lines not collapsed")
	}
	if !strings.Contains(after, `resource "aws_eip" "legacy_batch"`) {
		t.Errorf("neighbour removed")
	}
	exprs := map[string]string{}
	for _, o := range res.OrphanedReferences {
		exprs[o.Expression] = o.Block
	}
	if exprs["aws_nat_gateway.legacy_batch.id"] != "aws_route.private_nat" || exprs["aws_nat_gateway.legacy_batch.public_ip"] != "output.nat_ip" {
		t.Errorf("orphans: %+v", res.OrphanedReferences)
	}
}

func TestBatchAtomicAndDryRun(t *testing.T) {
	root := copyRepo(t)
	before := read(t, root, compute)
	good := patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource", BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "instance_type", Value: `"t3.micro"`}
	bad := good
	bad.Attr = "nope"
	_, e := run1(t, root, false, good, bad)
	if e == nil || e.Code != patcher.CodeAttributeNotFound || e.OpIndex == nil || *e.OpIndex != 1 {
		t.Fatalf("want attribute_not_found at op 1, got %+v", e)
	}
	if read(t, root, compute) != before {
		t.Fatal("batch failure wrote a file")
	}
	// dry run
	res := mustRun(t, root, true, good)
	if read(t, root, compute) != before || res.LinesChanged != 2 {
		t.Fatal("dry run modified file or produced no diff")
	}
	// combined diff across files
	other := patcher.Op{Op: "update_attribute", File: "envs/prod/terraform.tfvars", Attr: "region", Value: `"eu-west-1"`}
	res = mustRun(t, root, false, good, other)
	if len(res.Files) != 2 || strings.Count(res.UnifiedDiff, "--- a/") != 2 || res.LinesChanged != 4 {
		t.Errorf("combined diff wrong: %+v", res)
	}
}

func TestCRLFPreserved(t *testing.T) {
	root := copyRepo(t)
	raw := bytes.ReplaceAll([]byte(read(t, root, compute)), []byte("\n"), []byte("\r\n"))
	if err := os.WriteFile(filepath.Join(root, compute), raw, 0o644); err != nil {
		t.Fatal(err)
	}
	res := mustRun(t, root, false, patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource",
		BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "instance_type", Value: `"m6i.large"`})
	out := read(t, root, compute)
	if strings.Count(out, "\r\n") != strings.Count(out, "\n") {
		t.Error("bare LF introduced into CRLF file")
	}
	if res.LinesChanged != 2 || strings.Contains(res.UnifiedDiff, "\r") {
		t.Errorf("diff wrong: %q", res.UnifiedDiff)
	}
	if string(raw) == out || len(raw) == len(out) && !strings.Contains(out, "m6i.large") {
		t.Error("not edited")
	}
}

func TestErrors(t *testing.T) {
	root := copyRepo(t)
	cases := []struct {
		op   patcher.Op
		code string
	}{
		{patcher.Op{Op: "update_attribute", File: "../x.tf", Attr: "a", Value: "1"}, patcher.CodePathOutsideRepo},
		{patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource", BlockLabels: []string{"aws_instance", "api_worker"}, Attr: "instance_type", Value: `"unterminated`}, patcher.CodeInvalidValue},
		{patcher.Op{Op: "update_attribute", File: compute, BlockType: "resource", BlockLabels: []string{"aws_instance", "zzz"}, Attr: "a", Value: "1"}, patcher.CodeBlockNotFound},
		{patcher.Op{Op: "update_attribute", File: "envs/prod/missing.tf", Attr: "a", Value: "1"}, patcher.CodeIO},
		{patcher.Op{Op: "bogus"}, patcher.CodeUsage},
	}
	for _, c := range cases {
		if _, e := run1(t, root, true, c.op); e == nil || e.Code != c.code {
			t.Errorf("%+v: got %v want %s", c.op, e, c.code)
		}
	}
	bad := filepath.Join(root, "envs/prod/bad.tf")
	_ = os.WriteFile(bad, []byte("resource \"a\" {\n"), 0o644)
	if _, e := run1(t, root, true, patcher.Op{Op: "update_attribute", File: "envs/prod/bad.tf", Attr: "a", Value: "1"}); e == nil || e.Code != patcher.CodeParse {
		t.Errorf("want parse_error, got %v", e)
	}
}

func TestFmtCheckDetectsMisalignment(t *testing.T) {
	res, e := patcher.Fmt("testdata", "unformatted/bad.tf", "", true)
	if e != nil {
		t.Fatal(e)
	}
	if *res.Formatted || len(res.Files) != 1 || !strings.Contains(res.UnifiedDiff, "+  ami           = \"ami-1\"") {
		t.Errorf("fmt check missed misalignment: %+v", res)
	}
	root := copyRepo(t)
	res, e = patcher.Fmt(root, "", "envs", true)
	if e != nil || !*res.Formatted {
		t.Errorf("fixtures must be fmt clean: %+v %v", res, e)
	}
}

func TestInspectRefsValidate(t *testing.T) {
	root := copyRepo(t)
	res, e := patcher.Inspect(root, compute, "")
	if e != nil {
		t.Fatal(e)
	}
	var found bool
	for _, b := range res.Blocks {
		if b.Address == "aws_instance.api_worker" {
			found = true
			if len(b.LeadingComments) != 2 || len(b.Blocks) != 2 {
				t.Errorf("block info: %+v", b)
			}
			for _, a := range b.Attributes {
				if a.Name == "instance_type" && string(a.Value) != `"m5.2xlarge"` {
					t.Errorf("literal value: %s", a.Value)
				}
			}
		}
	}
	if !found {
		t.Error("api_worker not inspected")
	}
	tv, _ := patcher.Inspect(root, "envs/prod/terraform.tfvars", "")
	if len(tv.TopLevelAttributes) != 2 {
		t.Errorf("tfvars attrs: %+v", tv.TopLevelAttributes)
	}
	refs, e := patcher.FindRefs(root, "module.vpc")
	if e != nil || len(refs.References) < 4 {
		t.Errorf("refs: %+v %v", refs, e)
	}
	v, e := patcher.Validate(root, "envs/prod")
	if e != nil || !*v.Valid {
		t.Fatalf("fixture should validate: %+v %v", v, e)
	}
	_ = os.WriteFile(filepath.Join(root, "envs/prod/extra.tf"), []byte("resource \"aws_instance\" \"api_worker\" {\n  ami = var.nope\n  x = local.nada\n}\n"), 0o644)
	v, _ = patcher.Validate(root, "envs/prod")
	if *v.Valid || len(v.Diagnostics) < 3 {
		t.Errorf("expected duplicate + undeclared diagnostics: %+v", v.Diagnostics)
	}
}

func TestAppendBlockAfterAnchor(t *testing.T) {
	dir := t.TempDir()
	src := "resource \"aws_instance\" \"web\" {\n  ami = \"ami-1\"\n}\n\nresource \"aws_eip\" \"ip\" {\n}\n"
	if err := os.WriteFile(filepath.Join(dir, "main.tf"), []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	block := "# snipops:scream-test\nresource \"aws_ec2_instance_state\" \"snipops_scream_web\" {\n  instance_id = aws_instance.web.id\n  state       = \"stopped\"\n}"
	op := patcher.Op{Op: "append_block", File: "main.tf", BlockType: "resource", BlockLabels: []string{"aws_instance", "web"}, Value: block}
	mustRun(t, dir, false, op)
	got := read(t, dir, "main.tf")
	want := "resource \"aws_instance\" \"web\" {\n  ami = \"ami-1\"\n}\n\n" + block + "\n\nresource \"aws_eip\" \"ip\" {\n}\n"
	if got != want {
		t.Fatalf("unexpected:\n%s", got)
	}
	// Same block again: no change. A different body under the same address: refused.
	res := mustRun(t, dir, false, op)
	if res.LinesChanged != 0 {
		t.Fatalf("expected no-op, changed %d", res.LinesChanged)
	}
	bad := op
	bad.Value = strings.Replace(block, "stopped", "running", 1)
	if _, e := patcher.Run(patcher.Request{RepoRoot: dir, Ops: []patcher.Op{bad}}); e == nil {
		t.Fatal("expected a conflict for a different block body")
	}
	// Removing the anchor and the appended block together leaves the rest intact.
	f := false
	if _, e := patcher.Run(patcher.Request{RepoRoot: dir, DryRun: &f, Ops: []patcher.Op{
		{Op: "remove_block", File: "main.tf", BlockType: "resource", BlockLabels: []string{"aws_ec2_instance_state", "snipops_scream_web"}},
		{Op: "remove_block", File: "main.tf", BlockType: "resource", BlockLabels: []string{"aws_instance", "web"}},
	}}); e != nil {
		t.Fatal(e)
	}
	if got := read(t, dir, "main.tf"); got != "resource \"aws_eip\" \"ip\" {\n}\n" {
		t.Fatalf("after removal:\n%q", got)
	}
}
