// Package otlp sends spans to an OTLP/HTTP endpoint with the OpenTelemetry Go
// SDK's OTLP exporter client (plan SC2), so the protocol isn't hand-written.
package otlp

import (
	"context"
	"encoding/hex"
	"fmt"
	"sort"
	"strings"
	"time"

	"go.opentelemetry.io/otel/exporters/otlp/otlptrace"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	commonpb "go.opentelemetry.io/proto/otlp/common/v1"
	resourcepb "go.opentelemetry.io/proto/otlp/resource/v1"
	tracepb "go.opentelemetry.io/proto/otlp/trace/v1"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/span"
)

// Exporter posts spans to {endpoint}/v1/traces.
type Exporter struct {
	client otlptrace.Client
}

// NewExporter returns an Exporter for an endpoint such as http://jaeger:4318.
func NewExporter(ctx context.Context, endpoint string) (*Exporter, error) {
	client := otlptracehttp.NewClient(
		otlptracehttp.WithEndpointURL(strings.TrimRight(endpoint, "/")+"/v1/traces"),
		otlptracehttp.WithTimeout(5*time.Second),
		// TODO(SC4, SC8): the retry policy is chosen by preliminary testing and set
		// through environment variables. Until then a failed export is dropped.
		otlptracehttp.WithRetry(otlptracehttp.RetryConfig{Enabled: false}),
	)
	if err := client.Start(ctx); err != nil {
		return nil, fmt.Errorf("start OTLP client: %w", err)
	}
	return &Exporter{client: client}, nil
}

// Export sends the spans in one request.
func (e *Exporter) Export(ctx context.Context, spans []span.Span) error {
	resourceSpans, err := encode(spans)
	if err != nil {
		return err
	}
	if err := e.client.UploadTraces(ctx, resourceSpans); err != nil {
		return fmt.Errorf("upload spans: %w", err)
	}
	return nil
}

// Shutdown releases the client's resources. Call it after the last Export.
func (e *Exporter) Shutdown(ctx context.Context) error {
	return e.client.Stop(ctx)
}

// encode groups spans by service, because OTLP puts service.name on the resource.
func encode(spans []span.Span) ([]*tracepb.ResourceSpans, error) {
	var services []string
	byService := map[string][]*tracepb.Span{}
	for _, s := range spans {
		encoded, err := encodeSpan(s)
		if err != nil {
			return nil, err
		}
		if _, seen := byService[s.Service]; !seen {
			services = append(services, s.Service)
		}
		byService[s.Service] = append(byService[s.Service], encoded)
	}

	out := make([]*tracepb.ResourceSpans, 0, len(services))
	for _, service := range services {
		out = append(out, &tracepb.ResourceSpans{
			Resource: &resourcepb.Resource{
				Attributes: []*commonpb.KeyValue{attribute("service.name", service)},
			},
			ScopeSpans: []*tracepb.ScopeSpans{{
				Scope: &commonpb.InstrumentationScope{Name: "sltrace-sidecar"},
				Spans: byService[service],
			}},
		})
	}
	return out, nil
}

func encodeSpan(s span.Span) (*tracepb.Span, error) {
	traceID, err := hex.DecodeString(s.TraceID)
	if err != nil {
		return nil, fmt.Errorf("decode trace_id: %w", err)
	}
	spanID, err := hex.DecodeString(s.SpanID)
	if err != nil {
		return nil, fmt.Errorf("decode span_id: %w", err)
	}
	out := &tracepb.Span{
		TraceId:           traceID,
		SpanId:            spanID,
		Name:              s.Name,
		Kind:              tracepb.Span_SPAN_KIND_SERVER,
		StartTimeUnixNano: uint64(s.StartUnixNano),
		EndTimeUnixNano:   uint64(s.EndUnixNano),
	}
	if s.ParentSpanID != "" {
		if out.ParentSpanId, err = hex.DecodeString(s.ParentSpanID); err != nil {
			return nil, fmt.Errorf("decode parent_span_id: %w", err)
		}
	}
	switch s.Status {
	case "ok":
		out.Status = &tracepb.Status{Code: tracepb.Status_STATUS_CODE_OK}
	case "error":
		out.Status = &tracepb.Status{Code: tracepb.Status_STATUS_CODE_ERROR}
	}

	keys := make([]string, 0, len(s.Attributes))
	for key := range s.Attributes {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		out.Attributes = append(out.Attributes, attribute(key, s.Attributes[key]))
	}
	return out, nil
}

func attribute(key string, value any) *commonpb.KeyValue {
	var encoded *commonpb.AnyValue
	switch v := value.(type) {
	case bool:
		encoded = &commonpb.AnyValue{Value: &commonpb.AnyValue_BoolValue{BoolValue: v}}
	case float64: // JSON numbers decode as float64.
		encoded = &commonpb.AnyValue{Value: &commonpb.AnyValue_DoubleValue{DoubleValue: v}}
	case string:
		encoded = &commonpb.AnyValue{Value: &commonpb.AnyValue_StringValue{StringValue: v}}
	default:
		encoded = &commonpb.AnyValue{Value: &commonpb.AnyValue_StringValue{StringValue: fmt.Sprint(v)}}
	}
	return &commonpb.KeyValue{Key: key, Value: encoded}
}
