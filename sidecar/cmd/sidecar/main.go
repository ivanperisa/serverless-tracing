// Command sidecar reads spans from a Unix datagram socket and exports them.
//
// Requirements: docs/plan.md, section 4.3 (SC1–SC8). Status: docs/plan-status.md.
package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"strconv"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/ivanperisa/serverless-tracing/sidecar/internal/otlp"
	"github.com/ivanperisa/serverless-tracing/sidecar/internal/span"
)

const (
	defaultSocketPath = "/var/run/sltrace/spans.sock"
	defaultEndpoint   = "http://jaeger.observability.svc.cluster.local:4318"
	maxDatagramSize   = 64 * 1024
	readPollInterval  = 100 * time.Millisecond
)

// config holds the settings that experiments tune (SC8). They are listed in
// docs/architecture.md.
type config struct {
	batchSize      int
	flushInterval  time.Duration
	bufferCapacity int
	retryAttempts  int
	retryDelay     time.Duration
	shutdownQuiet  time.Duration
}

// counters are logged at shutdown (SC6).
type counters struct {
	received atomic.Int64
	exported atomic.Int64
	dropped  atomic.Int64
}

func main() {
	ctx, stop := signal.NotifyContext(
		context.Background(),
		syscall.SIGTERM,
		syscall.SIGINT,
	)
	defer stop()

	socketPath := getenv("SLTRACE_SOCKET_PATH", defaultSocketPath)

	exporter, err := otlp.NewExporter(
		context.Background(),
		getenv("SLTRACE_OTLP_ENDPOINT", defaultEndpoint),
	)
	if err != nil {
		slog.Error("sidecar failed", "error", err)
		os.Exit(1)
	}

	slog.Info("sidecar starting", "socket", socketPath)
	runErr := run(ctx, socketPath, exporter)

	shutdownCtx, cancel := context.WithTimeout(
		context.Background(),
		5*time.Second,
	)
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

func run(ctx context.Context, socketPath string, exporter *otlp.Exporter) error {
	cfg := loadConfig()

	if err := os.Remove(socketPath); err != nil &&
		!errors.Is(err, os.ErrNotExist) {
		return err
	}

	conn, err := net.ListenUnixgram(
		"unixgram",
		&net.UnixAddr{Name: socketPath, Net: "unixgram"},
	)
	if err != nil {
		return err
	}
	defer func() {
		if err := conn.Close(); err != nil {
			slog.Warn("socket close failed", "error", err)
		}
	}()

	if err := os.Chmod(socketPath, 0o666); err != nil {
		return err
	}

	slog.Info("sidecar configured",
		"batch_size", cfg.batchSize,
		"flush_interval", cfg.flushInterval,
		"buffer_capacity", cfg.bufferCapacity,
		"retry_attempts", cfg.retryAttempts,
		"retry_delay", cfg.retryDelay,
		"shutdown_quiet", cfg.shutdownQuiet,
	)

	stats := counters{}
	spans := make(chan span.Span, cfg.bufferCapacity)
	exportDone := make(chan struct{})

	// Exporting has its own goroutine, so that a slow export doesn't stop the
	// reader (SC1, SC3).
	go func() {
		defer close(exportDone)

		batch := make([]span.Span, 0, cfg.batchSize)
		ticker := time.NewTicker(cfg.flushInterval)
		defer ticker.Stop()

		flush := func() {
			if len(batch) == 0 {
				return
			}

			current := batch
			batch = make([]span.Span, 0, cfg.batchSize)

			if err := exportWithRetry(current, exporter, cfg); err != nil {
				stats.dropped.Add(int64(len(current)))
				slog.Warn("dropping batch after failed exports",
					"spans", len(current),
					"error", err,
				)
				return
			}

			stats.exported.Add(int64(len(current)))
		}

		for {
			select {
			case s, ok := <-spans:
				if !ok {
					flush()
					return
				}

				batch = append(batch, s)
				if len(batch) >= cfg.batchSize {
					flush()
				}

			case <-ticker.C:
				flush()
			}
		}
	}()

	datagram := make([]byte, maxDatagramSize)
	shuttingDown := false
	shutdownStarted := time.Time{}
	lastReceived := time.Time{}

	var readErr error

	for {
		if ctx.Err() != nil && !shuttingDown {
			shuttingDown = true
			shutdownStarted = time.Now()
			lastReceived = shutdownStarted
			slog.Info("shutdown requested; draining socket")
		}

		if err := conn.SetReadDeadline(
			time.Now().Add(readPollInterval),
		); err != nil {
			readErr = err
			break
		}

		n, err := conn.Read(datagram)
		if err != nil {
			var netErr net.Error
			if errors.As(err, &netErr) && netErr.Timeout() {
				// Only an empty socket counts as quiet (SC5). While the buffer
				// is full, time passes but spans may still be queued.
				if shuttingDown && time.Since(lastReceived) >= cfg.shutdownQuiet {
					break
				}
				continue
			}

			readErr = err
			break
		}

		stats.received.Add(1)
		lastReceived = time.Now()

		s, err := span.Parse(datagram[:n])
		if err != nil {
			stats.dropped.Add(1)
			slog.Warn("dropping malformed span", "error", err)
			continue
		}

		// Blocks while the buffer is full. The socket's queue then fills up, and
		// the client drops and counts what doesn't fit (CL4, CL5).
		spans <- s
	}

	close(spans)
	<-exportDone

	slog.Info("sidecar span counts",
		"received", stats.received.Load(),
		"exported", stats.exported.Load(),
		"dropped", stats.dropped.Load(),
	)

	if shuttingDown {
		slog.Info("socket drained; shutdown complete", "shutdown_duration", time.Since(shutdownStarted))
	}

	return readErr
}

// exportWithRetry tries once, and then up to cfg.retryAttempts more times (SC4).
func exportWithRetry(
	batch []span.Span,
	exporter *otlp.Exporter,
	cfg config,
) error {
	var lastErr error

	for attempt := 0; attempt <= cfg.retryAttempts; attempt++ {
		ctx, cancel := context.WithTimeout(
			context.Background(),
			5*time.Second,
		)
		err := exporter.Export(ctx, batch)
		cancel()
		if err == nil {
			return nil
		}
		lastErr = err
		if attempt < cfg.retryAttempts {
			slog.Warn("export failed; retrying",
				"attempt", attempt+1,
				"max_retries", cfg.retryAttempts,
				"error", err,
			)
			time.Sleep(cfg.retryDelay)
		}
	}
	return lastErr
}

func loadConfig() config {
	cfg := config{
		batchSize:      100,
		flushInterval:  1 * time.Second,
		bufferCapacity: 1000,
		retryAttempts:  3,
		retryDelay:     100 * time.Millisecond,
		shutdownQuiet:  250 * time.Millisecond,
	}

	cfg.batchSize = envInt("SLTRACE_BATCH_SIZE", cfg.batchSize)
	cfg.bufferCapacity = envInt(
		"SLTRACE_BUFFER_CAPACITY",
		cfg.bufferCapacity,
	)
	cfg.retryAttempts = envInt(
		"SLTRACE_RETRY_ATTEMPTS",
		cfg.retryAttempts,
	)

	cfg.flushInterval = envDuration(
		"SLTRACE_FLUSH_INTERVAL",
		cfg.flushInterval,
	)
	cfg.retryDelay = envDuration(
		"SLTRACE_RETRY_DELAY",
		cfg.retryDelay,
	)
	cfg.shutdownQuiet = envDuration(
		"SLTRACE_SHUTDOWN_QUIET_PERIOD",
		cfg.shutdownQuiet,
	)

	if cfg.batchSize < 1 {
		cfg.batchSize = 1
	}
	if cfg.bufferCapacity < 1 {
		cfg.bufferCapacity = 1
	}
	if cfg.batchSize > cfg.bufferCapacity {
		cfg.batchSize = cfg.bufferCapacity
	}
	if cfg.retryAttempts < 0 {
		cfg.retryAttempts = 0
	}

	return cfg
}

func envInt(key string, fallback int) int {
	value := os.Getenv(key)
	if value == "" {
		return fallback
	}

	parsed, err := strconv.Atoi(value)
	if err != nil {
		slog.Warn("invalid integer environment variable",
			"key", key,
			"value", value,
		)
		return fallback
	}
	return parsed
}

func envDuration(key string, fallback time.Duration) time.Duration {
	value := os.Getenv(key)
	if value == "" {
		return fallback
	}

	parsed, err := time.ParseDuration(value)
	if err != nil || parsed <= 0 {
		slog.Warn("invalid duration environment variable",
			"key", key,
			"value", value,
		)
		return fallback
	}
	return parsed
}

func getenv(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}
