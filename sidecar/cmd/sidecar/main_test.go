package main

import (
	"context"
	"encoding/hex"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	coltracepb "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	"google.golang.org/protobuf/proto"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
)

const validExample = "../../../contract/examples/valid/full.json"

func TestRunExportsSpansFromSocket(t *testing.T) {
	requests := make(chan *coltracepb.ExportTraceServiceRequest, 1)
	jaeger := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/traces" {
			t.Errorf("unexpected path %s", r.URL.Path)
		}
		body, _ := io.ReadAll(r.Body)
		decoded := &coltracepb.ExportTraceServiceRequest{}
		if err := proto.Unmarshal(body, decoded); err != nil {
			t.Errorf("decode request: %v", err)
		}
		w.Header().Set("Content-Type", "application/x-protobuf")
		requests <- decoded
	}))
	defer jaeger.Close()

	// Not t.TempDir: Unix socket paths are limited to about 100 characters.
	dir, err := os.MkdirTemp("/tmp", "sl")
	if err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(dir)
	socketPath := filepath.Join(dir, "s.sock")

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	exporter, err := otlp.NewExporter(ctx, jaeger.URL)
	if err != nil {
		t.Fatal(err)
	}
	go func() { done <- run(ctx, socketPath, exporter) }()

	example, err := os.ReadFile(validExample)
	if err != nil {
		t.Fatal(err)
	}
	conn := dialWhenReady(t, socketPath)
	defer conn.Close()
	if _, err := conn.Write([]byte("not json")); err != nil {
		t.Fatal(err)
	}
	if _, err := conn.Write(example); err != nil {
		t.Fatal(err)
	}

	select {
	case got := <-requests:
		exported := got.GetResourceSpans()[0].GetScopeSpans()[0].GetSpans()[0]
		if id := hex.EncodeToString(exported.GetTraceId()); id != "4bf92f3577b34da6a3ce929d0e0e4736" {
			t.Errorf("unexpected traceId %s", id)
		}
		if id := hex.EncodeToString(exported.GetParentSpanId()); id != "00f067aa0ba902b7" {
			t.Errorf("unexpected parentSpanId %s", id)
		}
		if start := exported.GetStartTimeUnixNano(); start != 1793404800010000000 {
			t.Errorf("unexpected startTimeUnixNano %d", start)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("span was not exported")
	}

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Errorf("run returned error: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("run did not stop after cancel")
	}
}

func dialWhenReady(t *testing.T, socketPath string) net.Conn {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		conn, err := net.Dial("unixgram", socketPath)
		if err == nil {
			return conn
		}
		if time.Now().After(deadline) {
			t.Fatalf("socket not ready: %v", err)
		}
		time.Sleep(10 * time.Millisecond)
	}
}
