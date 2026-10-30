// Command sidecar reads spans from a Unix datagram socket and exports them.
//
// Walking-skeleton version: every span is exported as soon as it arrives.
//
// TODO(sidecar owner):
//   - bounded in-memory buffer and batched export
//   - flush on SIGTERM without losing spans the function is still sending
//     (see docs/open-questions.md, question 2)
//   - retry on export failure
//   - /metrics endpoint with received, exported and dropped span counters
package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
	"github.com/ivanperisa/serverless-tracing/sidecar/internal/span"
)

const (
	defaultSocketPath = "/var/run/sltrace/spans.sock"
	defaultEndpoint   = "http://jaeger.observability.svc.cluster.local:4318"
	maxDatagramSize   = 64 * 1024
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()

	socketPath := getenv("SLTRACE_SOCKET_PATH", defaultSocketPath)
	exporter := otlp.NewExporter(getenv("SLTRACE_OTLP_ENDPOINT", defaultEndpoint))

	slog.Info("sidecar starting", "socket", socketPath)
	if err := run(ctx, socketPath, exporter); err != nil {
		slog.Error("sidecar failed", "error", err)
		os.Exit(1)
	}
	slog.Info("sidecar stopped")
}

// run receives spans until ctx is cancelled.
func run(ctx context.Context, socketPath string, exporter *otlp.Exporter) error {
	if err := os.Remove(socketPath); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	conn, err := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: socketPath, Net: "unixgram"})
	if err != nil {
		return err
	}
	defer conn.Close()
	// The function container may run as a different user.
	if err := os.Chmod(socketPath, 0o666); err != nil {
		return err
	}

	stopWatching := context.AfterFunc(ctx, func() { conn.Close() })
	defer stopWatching()

	buf := make([]byte, maxDatagramSize)
	for {
		n, err := conn.Read(buf)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}

		s, err := span.Parse(buf[:n])
		if err != nil {
			slog.Warn("dropping malformed span", "error", err)
			continue
		}
		if err := exporter.Export(ctx, []span.Span{s}); err != nil {
			slog.Warn("dropping span after failed export", "error", err)
		}
	}
}

func getenv(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}
