package main

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
)

const validExample = "../../../contract/examples/valid/full.json"

func TestRunExportsSpansFromSocket(t *testing.T) {
	requests := make(chan map[string]any, 1)
	jaeger := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/traces" {
			t.Errorf("unexpected path %s", r.URL.Path)
		}
		body, _ := io.ReadAll(r.Body)
		var decoded map[string]any
		if err := json.Unmarshal(body, &decoded); err != nil {
			t.Errorf("decode request: %v", err)
		}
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
	go func() { done <- run(ctx, socketPath, otlp.NewExporter(jaeger.URL)) }()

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
		resource := got["resourceSpans"].([]any)[0].(map[string]any)
		scope := resource["scopeSpans"].([]any)[0].(map[string]any)
		exported := scope["spans"].([]any)[0].(map[string]any)
		if exported["traceId"] != "4bf92f3577b34da6a3ce929d0e0e4736" {
			t.Errorf("unexpected traceId %v", exported["traceId"])
		}
		if exported["parentSpanId"] != "00f067aa0ba902b7" {
			t.Errorf("unexpected parentSpanId %v", exported["parentSpanId"])
		}
		if exported["startTimeUnixNano"] != "1793404800010000000" {
			t.Errorf("unexpected startTimeUnixNano %v", exported["startTimeUnixNano"])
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
