package main

import (
	"bytes"
	"context"
	"encoding/hex"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	coltracepb "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	tracepb "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/protobuf/proto"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
)

const (
	validExample = "../../../contract/examples/valid/full.json"
	testTimeout  = 5 * time.Second
)

func TestRunExportsSpansFromSocket(t *testing.T) {
	jaeger := startJaeger(t, nil)
	sidecar := startSidecar(t, jaeger.url)

	sidecar.send(t, []byte("not json"))
	sidecar.send(t, readExample(t))
	sidecar.stop()
	sidecar.wait(t)

	spans := jaeger.nextBatch(t)
	if len(spans) != 1 {
		t.Fatalf("expected 1 span, got %d", len(spans))
	}
	if id := hex.EncodeToString(spans[0].GetTraceId()); id != "4bf92f3577b34da6a3ce929d0e0e4736" {
		t.Errorf("unexpected traceId %s", id)
	}
	if id := hex.EncodeToString(spans[0].GetParentSpanId()); id != "00f067aa0ba902b7" {
		t.Errorf("unexpected parentSpanId %s", id)
	}
	if start := spans[0].GetStartTimeUnixNano(); start != 1793404800010000000 {
		t.Errorf("unexpected startTimeUnixNano %d", start)
	}
}

// SC1: a slow export must not stop the reader. The 900 spans fit in the default
// buffer, but not in the socket's own queue.
func TestRunReadsWhileExporting(t *testing.T) {
	t.Setenv("SLTRACE_BATCH_SIZE", "1")
	release := make(chan struct{})
	jaeger := startJaeger(t, func(request int) int {
		if request == 1 {
			<-release
		}
		return http.StatusOK
	})
	sidecar := startSidecar(t, jaeger.url)
	t.Cleanup(unblock(release))

	example := readExample(t)
	sidecar.send(t, example)
	jaeger.awaitRequest(t)
	for range 900 {
		sidecar.send(t, example)
	}

	close(release)
	sidecar.stop()
	sidecar.wait(t)
	if got := jaeger.countSpans(); got != 901 {
		t.Errorf("expected 901 spans, got %d", got)
	}
}

// SC3: a full batch is exported without waiting for the interval.
func TestRunFlushesFullBatch(t *testing.T) {
	t.Setenv("SLTRACE_BATCH_SIZE", "2")
	t.Setenv("SLTRACE_FLUSH_INTERVAL", "1h")
	jaeger := startJaeger(t, nil)
	sidecar := startSidecar(t, jaeger.url)

	example := readExample(t)
	for range 3 {
		sidecar.send(t, example)
	}
	if got := len(jaeger.nextBatch(t)); got != 2 {
		t.Errorf("expected a batch of 2 spans, got %d", got)
	}
}

// SC3: an incomplete batch is exported after the interval.
func TestRunFlushesAfterInterval(t *testing.T) {
	t.Setenv("SLTRACE_BATCH_SIZE", "100")
	t.Setenv("SLTRACE_FLUSH_INTERVAL", "20ms")
	jaeger := startJaeger(t, nil)
	sidecar := startSidecar(t, jaeger.url)

	sidecar.send(t, readExample(t))
	if got := len(jaeger.nextBatch(t)); got != 1 {
		t.Errorf("expected a batch of 1 span, got %d", got)
	}
}

// SC4: a batch survives failed exports while retries are left.
func TestRunRetriesFailedExport(t *testing.T) {
	t.Setenv("SLTRACE_RETRY_ATTEMPTS", "2")
	t.Setenv("SLTRACE_RETRY_DELAY", "1ms")
	logs := captureLogs(t)
	jaeger := startJaeger(t, func(request int) int {
		if request <= 2 {
			return http.StatusServiceUnavailable
		}
		return http.StatusOK
	})
	sidecar := startSidecar(t, jaeger.url)

	sidecar.send(t, readExample(t))
	sidecar.stop()
	sidecar.wait(t)
	if got := jaeger.countSpans(); got != 1 {
		t.Errorf("expected 1 span, got %d", got)
	}
	expectLog(t, logs, "received=1 exported=1 dropped=0")
}

// SC4, SC6: after the last retry the batch is dropped, and counted. So is a
// malformed span.
func TestRunCountsDroppedSpans(t *testing.T) {
	t.Setenv("SLTRACE_RETRY_ATTEMPTS", "1")
	t.Setenv("SLTRACE_RETRY_DELAY", "1ms")
	logs := captureLogs(t)
	jaeger := startJaeger(t, func(int) int { return http.StatusServiceUnavailable })
	sidecar := startSidecar(t, jaeger.url)

	sidecar.send(t, []byte("not json"))
	sidecar.send(t, readExample(t))
	sidecar.stop()
	sidecar.wait(t)
	if got := len(jaeger.requests); got != 2 {
		t.Errorf("expected 1 export and 1 retry, got %d requests", got)
	}
	expectLog(t, logs, "received=2 exported=0 dropped=2")
}

// SC5: the function may still write after SIGTERM.
func TestRunExportsSpanSentAfterShutdown(t *testing.T) {
	t.Setenv("SLTRACE_FLUSH_INTERVAL", "1h")
	t.Setenv("SLTRACE_SHUTDOWN_QUIET_PERIOD", "1s")
	jaeger := startJaeger(t, nil)
	sidecar := startSidecar(t, jaeger.url)

	sidecar.stop()
	time.Sleep(2 * readPollInterval)
	sidecar.send(t, readExample(t))
	sidecar.wait(t)
	if got := jaeger.countSpans(); got != 1 {
		t.Errorf("expected 1 span, got %d", got)
	}
}

// SC5: while the buffer is full, the reader waits and the socket only looks
// quiet. Spans still queued in it must not be lost.
func TestRunDrainsSocketAfterFullBuffer(t *testing.T) {
	t.Setenv("SLTRACE_BATCH_SIZE", "1")
	t.Setenv("SLTRACE_BUFFER_CAPACITY", "1")
	t.Setenv("SLTRACE_SHUTDOWN_QUIET_PERIOD", "500ms")
	release := make(chan struct{})
	jaeger := startJaeger(t, func(request int) int {
		if request == 1 {
			<-release
		}
		return http.StatusOK
	})
	sidecar := startSidecar(t, jaeger.url)
	t.Cleanup(unblock(release))

	sidecar.stop()
	time.Sleep(2 * readPollInterval)
	example := readExample(t)
	for range 6 {
		sidecar.send(t, example)
	}
	jaeger.awaitRequest(t)
	time.Sleep(700 * time.Millisecond) // Longer than the quiet period.

	close(release)
	sidecar.wait(t)
	if got := jaeger.countSpans(); got != 6 {
		t.Errorf("expected 6 spans, got %d", got)
	}
}

func TestLoadConfig(t *testing.T) {
	defaults := config{
		batchSize:      100,
		flushInterval:  time.Second,
		bufferCapacity: 1000,
		retryAttempts:  3,
		retryDelay:     100 * time.Millisecond,
		shutdownQuiet:  250 * time.Millisecond,
	}
	custom := config{
		batchSize:      20,
		flushInterval:  5 * time.Minute,
		bufferCapacity: 50,
		retryAttempts:  0,
		retryDelay:     time.Second,
		shutdownQuiet:  2 * time.Second,
	}
	capped := defaults
	capped.batchSize = 10
	capped.bufferCapacity = 10

	tests := []struct {
		name string
		env  map[string]string
		want config
	}{
		{"defaults", nil, defaults},
		{"custom values", map[string]string{
			"SLTRACE_BATCH_SIZE":            "20",
			"SLTRACE_FLUSH_INTERVAL":        "300s",
			"SLTRACE_BUFFER_CAPACITY":       "50",
			"SLTRACE_RETRY_ATTEMPTS":        "0",
			"SLTRACE_RETRY_DELAY":           "1s",
			"SLTRACE_SHUTDOWN_QUIET_PERIOD": "2s",
		}, custom},
		{"invalid values use the defaults", map[string]string{
			"SLTRACE_BATCH_SIZE":     "many",
			"SLTRACE_FLUSH_INTERVAL": "15", // No unit.
		}, defaults},
		{"batch size is capped by the buffer", map[string]string{
			"SLTRACE_BUFFER_CAPACITY": "10",
		}, capped},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			for key, value := range tt.env {
				t.Setenv(key, value)
			}
			if got := loadConfig(); got != tt.want {
				t.Errorf("got %+v, want %+v", got, tt.want)
			}
		})
	}
}

// fakeJaeger records the requests it gets, and the batches it accepts.
type fakeJaeger struct {
	url      string
	requests chan struct{}
	batches  chan []*tracepb.Span
}

// startJaeger calls status with each request's number, starting at 1, to choose
// the response. A nil status accepts everything.
func startJaeger(t *testing.T, status func(request int) int) *fakeJaeger {
	t.Helper()
	jaeger := &fakeJaeger{
		requests: make(chan struct{}, 1000),
		batches:  make(chan []*tracepb.Span, 1000),
	}
	count := 0 // The sidecar exports one batch at a time.
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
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
		count++
		jaeger.requests <- struct{}{}
		w.Header().Set("Content-Type", "application/x-protobuf")
		if status != nil {
			if code := status(count); code != http.StatusOK {
				w.WriteHeader(code)
				return
			}
		}
		jaeger.batches <- decoded.GetResourceSpans()[0].GetScopeSpans()[0].GetSpans()
	}))
	t.Cleanup(server.Close)
	jaeger.url = server.URL
	return jaeger
}

func (j *fakeJaeger) awaitRequest(t *testing.T) {
	t.Helper()
	select {
	case <-j.requests:
	case <-time.After(testTimeout):
		t.Fatal("no export request")
	}
}

func (j *fakeJaeger) nextBatch(t *testing.T) []*tracepb.Span {
	t.Helper()
	select {
	case batch := <-j.batches:
		return batch
	case <-time.After(testTimeout):
		t.Fatal("no batch was exported")
		return nil
	}
}

// countSpans counts the spans accepted so far. Call it after the sidecar stopped.
func (j *fakeJaeger) countSpans() int {
	total := 0
	for {
		select {
		case batch := <-j.batches:
			total += len(batch)
		default:
			return total
		}
	}
}

// testSidecar is a running sidecar with a client connected to its socket.
type testSidecar struct {
	stop context.CancelFunc // Stands in for SIGTERM.
	done chan error
	conn net.Conn
}

func startSidecar(t *testing.T, endpoint string) *testSidecar {
	t.Helper()
	// t.TempDir() can exceed the length limit of socket paths.
	dir, err := os.MkdirTemp("/tmp", "sl")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := os.RemoveAll(dir); err != nil {
			t.Errorf("remove temporary directory: %v", err)
		}
	})
	exporter, err := otlp.NewExporter(context.Background(), endpoint)
	if err != nil {
		t.Fatal(err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	sidecar := &testSidecar{stop: cancel, done: make(chan error, 1)}
	socketPath := filepath.Join(dir, "s.sock")
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		sidecar.done <- run(ctx, socketPath, exporter)
	}()
	t.Cleanup(func() {
		cancel()
		<-finished
	})

	sidecar.conn = dialWhenReady(t, socketPath)
	t.Cleanup(func() {
		if err := sidecar.conn.Close(); err != nil {
			t.Errorf("close socket connection: %v", err)
		}
	})
	return sidecar
}

func (s *testSidecar) send(t *testing.T, datagram []byte) {
	t.Helper()
	if err := s.conn.SetWriteDeadline(time.Now().Add(testTimeout)); err != nil {
		t.Fatal(err)
	}
	if _, err := s.conn.Write(datagram); err != nil {
		t.Fatalf("send span: %v", err)
	}
}

func (s *testSidecar) wait(t *testing.T) {
	t.Helper()
	select {
	case err := <-s.done:
		if err != nil {
			t.Errorf("run returned error: %v", err)
		}
	case <-time.After(testTimeout):
		t.Fatal("run did not stop after shutdown")
	}
}

func readExample(t *testing.T) []byte {
	t.Helper()
	example, err := os.ReadFile(validExample)
	if err != nil {
		t.Fatal(err)
	}
	return example
}

// captureLogs returns the sidecar's log. Read it only after the sidecar stopped.
func captureLogs(t *testing.T) *bytes.Buffer {
	t.Helper()
	logs := &bytes.Buffer{}
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(logs, nil)))
	t.Cleanup(func() { slog.SetDefault(previous) })
	return logs
}

func expectLog(t *testing.T, logs *bytes.Buffer, want string) {
	t.Helper()
	if !strings.Contains(logs.String(), want) {
		t.Errorf("expected %q in the log:\n%s", want, logs)
	}
}

// unblock returns a cleanup that unblocks the fake Jaeger if the test failed early.
func unblock(release chan struct{}) func() {
	return func() {
		select {
		case <-release:
		default:
			close(release)
		}
	}
}

func dialWhenReady(t *testing.T, socketPath string) net.Conn {
	t.Helper()
	deadline := time.Now().Add(testTimeout)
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
