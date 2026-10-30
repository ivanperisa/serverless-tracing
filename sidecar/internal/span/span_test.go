package span

import (
	"os"
	"path/filepath"
	"testing"
)

const examples = "../../../contract/examples"

func TestParseContractExamples(t *testing.T) {
	for dir, wantValid := range map[string]bool{"valid": true, "invalid": false} {
		files, err := filepath.Glob(filepath.Join(examples, dir, "*.json"))
		if err != nil || len(files) == 0 {
			t.Fatalf("no examples in %s: %v", dir, err)
		}
		for _, file := range files {
			t.Run(dir+"/"+filepath.Base(file), func(t *testing.T) {
				data, err := os.ReadFile(file)
				if err != nil {
					t.Fatal(err)
				}
				_, err = Parse(data)
				if wantValid && err != nil {
					t.Errorf("want valid, got error: %v", err)
				}
				if !wantValid && err == nil {
					t.Error("want error, got valid span")
				}
			})
		}
	}
}
