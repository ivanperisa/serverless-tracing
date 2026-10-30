// Package otlp sends spans to an OTLP/HTTP endpoint using the JSON encoding.
//
// It uses only the standard library to keep the skeleton small. The sidecar
// owner may replace it with the OpenTelemetry Go libraries, if the extra memory
// still fits the 40 MB RSS target.
package otlp

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/span"
)

// Exporter posts spans to {endpoint}/v1/traces.
type Exporter struct {
	url    string
	client *http.Client
}

// NewExporter returns an Exporter for an endpoint such as http://jaeger:4318.
func NewExporter(endpoint string) *Exporter {
	return &Exporter{
		url:    strings.TrimRight(endpoint, "/") + "/v1/traces",
		client: &http.Client{Timeout: 5 * time.Second},
	}
}

// Export sends the spans in one request.
func (e *Exporter) Export(ctx context.Context, spans []span.Span) error {
	body, err := json.Marshal(encode(spans))
	if err != nil {
		return fmt.Errorf("encode spans: %w", err)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, e.url, bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("build request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := e.client.Do(req)
	if err != nil {
		return fmt.Errorf("post spans: %w", err)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("post spans: unexpected status %s", resp.Status)
	}
	return nil
}

const (
	spanKindServer  = 2
	statusCodeOK    = 1
	statusCodeError = 2
)

func encode(spans []span.Span) map[string]any {
	// OTLP groups spans by resource, and service.name lives on the resource.
	byService := map[string][]map[string]any{}
	for _, s := range spans {
		byService[s.Service] = append(byService[s.Service], encodeSpan(s))
	}

	resourceSpans := make([]map[string]any, 0, len(byService))
	for service, encoded := range byService {
		resourceSpans = append(resourceSpans, map[string]any{
			"resource": map[string]any{
				"attributes": []map[string]any{encodeAttribute("service.name", service)},
			},
			"scopeSpans": []map[string]any{{
				"scope": map[string]any{"name": "sltrace-sidecar"},
				"spans": encoded,
			}},
		})
	}
	return map[string]any{"resourceSpans": resourceSpans}
}

func encodeSpan(s span.Span) map[string]any {
	out := map[string]any{
		"traceId":           s.TraceID,
		"spanId":            s.SpanID,
		"name":              s.Name,
		"kind":              spanKindServer,
		"startTimeUnixNano": strconv.FormatInt(s.StartUnixNano, 10),
		"endTimeUnixNano":   strconv.FormatInt(s.EndUnixNano, 10),
	}
	if s.ParentSpanID != "" {
		out["parentSpanId"] = s.ParentSpanID
	}
	switch s.Status {
	case "ok":
		out["status"] = map[string]any{"code": statusCodeOK}
	case "error":
		out["status"] = map[string]any{"code": statusCodeError}
	}
	if len(s.Attributes) > 0 {
		attributes := make([]map[string]any, 0, len(s.Attributes))
		for key, value := range s.Attributes {
			attributes = append(attributes, encodeAttribute(key, value))
		}
		out["attributes"] = attributes
	}
	return out
}

func encodeAttribute(key string, value any) map[string]any {
	var encoded map[string]any
	switch v := value.(type) {
	case bool:
		encoded = map[string]any{"boolValue": v}
	case float64:
		encoded = map[string]any{"doubleValue": v}
	case string:
		encoded = map[string]any{"stringValue": v}
	default:
		encoded = map[string]any{"stringValue": fmt.Sprint(v)}
	}
	return map[string]any{"key": key, "value": encoded}
}
