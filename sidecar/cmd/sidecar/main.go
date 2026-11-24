// Command sidecar reads spans from a Unix datagram socket and exports them.
//
// Requirements: docs/plan.md, section 4.3 (SC1–SC8). Status: docs/plan-status.md.
//
// Walking-skeleton version: every span is exported as soon as it arrives.
//
// TODO(SC1): read spans into a bounded in-memory buffer.
// TODO(SC3): export a batch every N spans or T seconds, whichever comes first.
// TODO(SC4): retry a failed export a few times before dropping it.
// TODO(SC5): on SIGTERM, keep reading until the socket has been quiet for a
// short time, then flush the buffer and exit (risk R1).
// TODO(SC6): count received, exported and dropped spans, through metrics or
// shutdown logs.
// TODO(SC8): read batch size, flush interval, buffer capacity and retry policy
// from environment variables.
package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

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
	exporter, err := otlp.NewExporter(ctx, getenv("SLTRACE_OTLP_ENDPOINT", defaultEndpoint))
	if err != nil {
		slog.Error("sidecar failed", "error", err)
		os.Exit(1)
	}

	slog.Info("sidecar starting", "socket", socketPath)
	runErr := run(ctx, socketPath, exporter)

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := exporter.Shutdown(shutdownCtx); err != nil {
		slog.Warn("exporter shutdown failed", "error", err)
	}
	if runErr != nil {
		slog.Error("sidecar failed", "error", runErr)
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
