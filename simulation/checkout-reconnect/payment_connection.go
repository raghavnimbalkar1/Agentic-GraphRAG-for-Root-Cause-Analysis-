package main

import (
	"context"
	"fmt"
	"net"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"google.golang.org/grpc"
	"google.golang.org/grpc/backoff"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/status"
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

func chargePayment(ctx context.Context, conn *grpc.ClientConn, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	if err := waitForPayment(ctx, conn, 6*time.Second); err != nil {
		return nil, fmt.Errorf("payment channel not ready before charge: %w", err)
	}
	// Charge is not idempotent. Never issue a second call after an error.
	return pb.NewPaymentServiceClient(conn).Charge(ctx, req)
}

func waitForPayment(parent context.Context, conn *grpc.ClientConn, budget time.Duration) error {
	ctx, cancel := context.WithTimeout(parent, budget)
	defer cancel()
	client := healthpb.NewHealthClient(conn)
	for ctx.Err() == nil {
		attempt, stop := context.WithTimeout(ctx, 1500*time.Millisecond)
		reply, err := client.Check(attempt, &healthpb.HealthCheckRequest{}, grpc.WaitForReady(true))
		stop()
		if err == nil && reply.GetStatus() == healthpb.HealthCheckResponse_SERVING {
			return nil
		}
		if code := status.Code(err); code != codes.OK && code != codes.Unavailable && code != codes.DeadlineExceeded {
			return err
		}
		timer := time.NewTimer(200 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
		case <-timer.C:
		}
	}
	return ctx.Err()
}
