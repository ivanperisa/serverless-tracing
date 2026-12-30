package otlp

import (
	"os"
	"testing"

	commonpb "go.opentelemetry.io/proto/otlp/common/v1"
	tracepb "go.opentelemetry.io/proto/otlp/trace/v1"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/span"
)

func fullExample(t *testing.T) span.Span {
	t.Helper()
	data, err := os.ReadFile("../../../contract/examples/valid/full.json")
	if err != nil {
		t.Fatal(err)
	}
	s, err := span.Parse(data)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestEncodeSpanKeepsItsContent(t *testing.T) {
	s := fullExample(t)
	s.Status = "error"
	s.Attributes = map[string]any{"b": true, "n": 3.5, "s": "text"}

	got, err := encodeSpan(s)
	if err != nil {
		t.Fatal(err)
	}
	if got.GetName() != s.Name || got.GetEndTimeUnixNano() != uint64(s.EndUnixNano) {
		t.Errorf("name or end time changed: %v", got)
	}
	// The same kind as in the OTel modes, so that the modes export comparable spans.
	if got.GetKind() != tracepb.Span_SPAN_KIND_INTERNAL {
		t.Errorf("unexpected kind %v", got.GetKind())
	}
	if got.GetStatus().GetCode() != tracepb.Status_STATUS_CODE_ERROR {
		t.Errorf("unexpected status %v", got.GetStatus())
	}
	values := map[string]*commonpb.AnyValue{}
	for _, attribute := range got.GetAttributes() {
		values[attribute.GetKey()] = attribute.GetValue()
	}
	if len(values) != 3 || !values["b"].GetBoolValue() ||
		values["n"].GetDoubleValue() != 3.5 || values["s"].GetStringValue() != "text" {
		t.Errorf("unexpected attributes %v", values)
	}
}

func TestEncodeSpanWithoutStatusOrParent(t *testing.T) {
	s := fullExample(t)
	s.Status = ""
	s.ParentSpanID = ""

	got, err := encodeSpan(s)
	if err != nil {
		t.Fatal(err)
	}
	if got.GetStatus() != nil || len(got.GetParentSpanId()) != 0 {
		t.Errorf("expected no status and no parent, got %v", got)
	}
}

func TestEncodeGroupsSpansByService(t *testing.T) {
	a, b := fullExample(t), fullExample(t)
	a.Service, b.Service = "order-api", "order-writer"

	got, err := encode([]span.Span{a, b, a})
	if err != nil {
		t.Fatal(err)
	}
	counts := map[string]int{}
	for _, resource := range got {
		name := resource.GetResource().GetAttributes()[0].GetValue().GetStringValue()
		counts[name] += len(resource.GetScopeSpans()[0].GetSpans())
	}
	if len(got) != 2 || counts["order-api"] != 2 || counts["order-writer"] != 1 {
		t.Errorf("unexpected groups %v", counts)
	}
}
