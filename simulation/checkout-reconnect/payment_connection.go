package main

import (
	"context"
	"net"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"google.golang.org/grpc"
	"google.golang.org/grpc/backoff"
	"google.golang.org/grpc/credentials/insecure"
)

func newPaymentConn(addr string, dialer *net.Dialer) (*grpc.ClientConn, error) {
	// This Compose dependency is a single endpoint. Resolve it at each
	// transport dial so a removed DNS record cannot stall the channel resolver.
	return grpc.NewClient("passthrough:///"+addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithStatsHandler(otelgrpc.NewClientHandler()),
		grpc.WithNoProxy(),
		grpc.WithDisableRetry(),
		grpc.WithContextDialer(func(ctx context.Context, target string) (net.Conn, error) {
			return dialer.DialContext(ctx, "tcp", target)
		}),
		grpc.WithConnectParams(grpc.ConnectParams{
			Backoff: backoff.Config{
				BaseDelay: 250 * time.Millisecond, Multiplier: 1.6,
				Jitter: 0.2, MaxDelay: 2 * time.Second,
			},
			MinConnectTimeout: 3 * time.Second,
		}),
	)
}

func mustConnectPayment(addr string) *grpc.ClientConn {
	conn, err := newPaymentConn(addr, &net.Dialer{Timeout: 2 * time.Second, KeepAlive: 15 * time.Second})
	if err != nil {
		log.Fatalf("payment gRPC client initialization failed: %v", err)
	}
	return conn
}
