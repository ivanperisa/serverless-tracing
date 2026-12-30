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
	"sync"
	"testing"
	"time"

	coltracepb "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	"google.golang.org/protobuf/proto"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
)

const validExample = "../../../contract/examples/valid/full.json"

func TestRunExportsSpansFromSocket(t *testing.T) {
	t.Setenv("SLTRACE_BATCH_SIZE", "100")
	t.Setenv("SLTRACE_FLUSH_INTERVAL", "1h")
	t.Setenv("SLTRACE_SHUTDOWN_QUIET_PERIOD", "50ms")

	requests := make(chan *coltracepb.ExportTraceServiceRequest, 2)
	releaseFirst := make(chan struct{})

	var blockFirst sync.Once
	var releaseOnce sync.Once

	release := func() {
		releaseOnce.Do(func() {
			close(releaseFirst)
		})
	}
	defer release()

	jaeger := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/traces" {
			t.Errorf("unexpected path %s", r.URL.Path)
		}

		body, err := io.ReadAll(r.Body)
		if err != nil {
			t.Errorf("read request body: %v", err)
			return
		}

		decoded := &coltracepb.ExportTraceServiceRequest{}
		if err := proto.Unmarshal(body, decoded); err != nil {
			t.Errorf("decode request: %v", err)
			return
		}
		requests <- decoded
		blockFirst.Do(func() {
			<-releaseFirst
		})
		w.Header().Set("Content-Type", "application/x-protobuf")
	}))
	defer jaeger.Close()
	dir, err := os.MkdirTemp("/tmp", "sl")
	if err != nil {
		t.Fatal(err)
	}
	defer func(path string) {
		err := os.RemoveAll(path)
		if err != nil {
			t.Errorf("remove temporary directory: %v", err)
		}
	}(dir)
	socketPath := filepath.Join(dir, "s.sock")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	exporter, err := otlp.NewExporter(ctx, jaeger.URL)
	if err != nil {
		t.Fatal(err)
	}

	done := make(chan error, 1)

	go func() {
		done <- run(ctx, socketPath, exporter)
	}()

	example, err := os.ReadFile(validExample)
	if err != nil {
		t.Fatal(err)
	}
	conn := dialWhenReady(t, socketPath)
	defer func(conn net.Conn) {
		err := conn.Close()
		if err != nil {
			t.Errorf("close socket connection: %v", err)
		}
	}(conn)
	if _, err := conn.Write([]byte("not json")); err != nil {
		t.Fatal(err)
	}
	if _, err := conn.Write(example); err != nil {
		t.Fatal(err)
	}

	cancel()

	var firstExport *coltracepb.ExportTraceServiceRequest

	select {
	case firstExport = <-requests:
	case <-time.After(5 * time.Second):
		t.Fatal("first span was not exported")
	}

	exported := firstExport.GetResourceSpans()[0].
		GetScopeSpans()[0].GetSpans()[0]

	if id := hex.EncodeToString(exported.GetTraceId()); id !=
		"4bf92f3577b34da6a3ce929d0e0e4736" {
		t.Errorf("unexpected traceId %s", id)
	}

	if id := hex.EncodeToString(exported.GetParentSpanId()); id !=
		"00f067aa0ba902b7" {
		t.Errorf("unexpected parentSpanId %s", id)
	}

	if start := exported.GetStartTimeUnixNano(); start !=
		1793404800010000000 {
		t.Errorf("unexpected startTimeUnixNano %d", start)
	}

	// The first export is deliberately blocked. The reader must still
	// accept another datagram while the exporter is busy.
	if _, err := conn.Write(example); err != nil {
		t.Fatalf("send span during shutdown: %v", err)
	}

	release()

	select {
	case secondExport := <-requests:
		spans := secondExport.GetResourceSpans()[0].
			GetScopeSpans()[0].GetSpans()

		if len(spans) != 1 {
			t.Errorf("expected 1 span in second export, got %d", len(spans))
		}

	case <-time.After(5 * time.Second):
		t.Fatal("span received during shutdown was not exported")
	}
	select {
	case err := <-done:
		if err != nil {
			t.Errorf("run returned error: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("run did not stop after shutdown")
	}

	shutdownCtx, shutdownCancel := context.WithTimeout(
		context.Background(),
		5*time.Second,
	)
	defer shutdownCancel()

	if err := exporter.Shutdown(shutdownCtx); err != nil {
		t.Errorf("exporter shutdown failed: %v", err)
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
