// Package span defines the datagram format described in docs/span-contract.md.
package span

import (
	"encoding/json"
	"errors"
	"fmt"
)

// ContractVersion is the only value of the "v" field this sidecar accepts.
const ContractVersion = 1

// Span is one span as written to the socket by the tracing client.
type Span struct {
	Version       int            `json:"v"`
	TraceID       string         `json:"trace_id"`
	SpanID        string         `json:"span_id"`
	ParentSpanID  string         `json:"parent_span_id,omitempty"`
	Name          string         `json:"name"`
	Service       string         `json:"service"`
	StartUnixNano int64          `json:"start_unix_nano"`
	EndUnixNano   int64          `json:"end_unix_nano"`
	Status        string         `json:"status,omitempty"`
	Attributes    map[string]any `json:"attributes,omitempty"`
}

// Parse decodes and validates one datagram.
func Parse(data []byte) (Span, error) {
	var s Span
	if err := json.Unmarshal(data, &s); err != nil {
		return Span{}, fmt.Errorf("decode span: %w", err)
	}
	if err := s.validate(); err != nil {
		return Span{}, err
	}
	return s, nil
}

func (s Span) validate() error {
	switch {
	case s.Version != ContractVersion:
		return fmt.Errorf("unsupported contract version %d", s.Version)
	case !isHexID(s.TraceID, 32):
		return fmt.Errorf("invalid trace_id %q", s.TraceID)
	case !isHexID(s.SpanID, 16):
		return fmt.Errorf("invalid span_id %q", s.SpanID)
	case s.ParentSpanID != "" && !isHexID(s.ParentSpanID, 16):
		return fmt.Errorf("invalid parent_span_id %q", s.ParentSpanID)
	case s.Name == "":
		return errors.New("missing name")
	case s.Service == "":
		return errors.New("missing service")
	case s.StartUnixNano <= 0:
		return errors.New("missing start_unix_nano")
	case s.EndUnixNano < s.StartUnixNano:
		return errors.New("end_unix_nano is before start_unix_nano")
	case s.Status != "" && s.Status != "ok" && s.Status != "error":
		return fmt.Errorf("invalid status %q", s.Status)
	}
	return nil
}

// isHexID reports whether id is lowercase hex of the given length and not all zeros.
func isHexID(id string, length int) bool {
	if len(id) != length {
		return false
	}
	allZero := true
	for _, c := range id {
		if (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
		if c != '0' {
			allZero = false
		}
	}
	return !allZero
}
