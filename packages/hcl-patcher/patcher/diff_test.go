package patcher

import (
	"strings"
	"testing"
)

func TestUnifiedDiffHunks(t *testing.T) {
	var a, b []string
	for i := 1; i <= 30; i++ {
		a = append(a, "line"+string(rune('a'+i%26)))
	}
	b = append(b, a...)
	b[2] = "CHANGED"
	b[25] = "CHANGED2"
	d := UnifiedDiff("f.tf", strings.Join(a, "\n")+"\n", strings.Join(b, "\n")+"\n")
	if strings.Count(d, "@@ ") != 2 {
		t.Fatalf("expected 2 hunks:\n%s", d)
	}
	if CountChangedLines(d) != 4 {
		t.Fatalf("lines changed: %d", CountChangedLines(d))
	}
	if UnifiedDiff("f", "x\n", "x\n") != "" {
		t.Fatal("equal texts must produce empty diff")
	}
}

func TestDetectEOL(t *testing.T) {
	if detectEOL([]byte("a\r\nb\r\n")) != "\r\n" || detectEOL([]byte("a\nb\n")) != "\n" {
		t.Fatal("eol detection")
	}
}
