// Command sidecar reads spans from a Unix datagram socket and exports them.
//
// Requirements: docs/plan.md, section 4.3 (SC1–SC8). Status: docs/plan-status.md.
//

package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"strconv"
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

type config struct {
	batchSize      int
	flushInterval  time.Duration
	bufferCapacity int
	retryAttempts  int
	retryDelay     time.Duration
	shutdownQuiet  time.Duration
}

type counters struct {
	received int
	exported int
	dropped  int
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
	defer func(conn *net.UnixConn) {
		err := conn.Close()
		if err != nil {
		}
	}(conn)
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

	buffer := make([]span.Span, 0, cfg.bufferCapacity)
	stats := counters{}
	datagram := make([]byte, maxDatagramSize)
	lastFlush := time.Now()
	shuttingDown := false
	shutdownFlushed := false
	shutdownStarted := time.Time{}
	lastReceived := time.Time{}

	flush := func() {
		if len(buffer) == 0 {
			return
		}

		batch := buffer
		buffer = make([]span.Span, 0, cfg.bufferCapacity)
		if err := exportWithRetry(
			batch,
			exporter,
			cfg,
		); err != nil {
			stats.dropped += len(batch)
			slog.Warn("dropping batch after failed exports",
				"spans", len(batch),
				"error", err,
			)
		} else {
			stats.exported += len(batch)
		}
		lastFlush = time.Now()
	}

	defer func() {
		slog.Info("sidecar span counts",
			"received", stats.received,
			"exported", stats.exported,
			"dropped", stats.dropped,
		)
	}()

	for {
		if ctx.Err() != nil && !shuttingDown {
			shuttingDown = true
			shutdownFlushed = false
			shutdownStarted = time.Now()
			lastReceived = shutdownStarted
			slog.Info("shutdown requested; draining socket")
		}
		if shuttingDown &&
			time.Since(lastReceived) >= cfg.shutdownQuiet {
			if shutdownFlushed {
				slog.Info("socket drained; shutdown complete",
					"shutdown_duration", time.Since(shutdownStarted),
				)
				return nil
			}
			flush()
			shutdownFlushed = true
			lastReceived = time.Now()
			continue
		}

		if len(buffer) > 0 &&
			time.Since(lastFlush) >= cfg.flushInterval {
			flush()
		}

		if err := conn.SetReadDeadline(
			time.Now().Add(readPollInterval),
		); err != nil {
			return err
		}
		n, err := conn.Read(datagram)

		if err != nil {
			var netErr net.Error

			if errors.As(err, &netErr) && netErr.Timeout() {
				continue
			}
			flush()
			if shuttingDown {
				return nil
			}
			return err
		}

		stats.received++
		lastReceived = time.Now()
		if shuttingDown {
			shutdownFlushed = false
		}
		s, err := span.Parse(datagram[:n])
		if err != nil {
			stats.dropped++
			slog.Warn("dropping malformed span", "error", err)
			continue
		}
		if len(buffer) >= cfg.bufferCapacity {
			flush()
		}
		buffer = append(buffer, s)
		if len(buffer) >= cfg.batchSize {
			flush()
		}
	}
}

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
