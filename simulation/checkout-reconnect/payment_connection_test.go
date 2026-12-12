package main

import (
	"context"
	"net"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"golang.org/x/net/dns/dnsmessage"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/connectivity"
	"google.golang.org/grpc/health"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/status"
)

type observedPayment struct {
	pb.UnimplementedPaymentServiceServer
	charges atomic.Int32
}

func (p *observedPayment) Charge(context.Context, *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	p.charges.Add(1)
	return nil, status.Error(codes.Unavailable, "simulated ambiguous charge result")
}

func TestChargeWaitsForSameChannelHealthAndNeverReplays(t *testing.T) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	payment := &observedPayment{}
	hc := health.NewServer()
	hc.SetServingStatus("", healthpb.HealthCheckResponse_NOT_SERVING)
	server := grpc.NewServer()
	pb.RegisterPaymentServiceServer(server, payment)
	healthpb.RegisterHealthServer(server, hc)
	go server.Serve(listener)
	defer server.Stop()

	conn, err := newPaymentConn(listener.Addr().String(), &net.Dialer{Timeout: time.Second})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	_, err = chargePayment(ctx, conn, &pb.ChargeRequest{})
	if err == nil || payment.charges.Load() != 0 {
		t.Fatalf("charge dispatched before a serving payment check: %v", err)
	}

	hc.SetServingStatus("", healthpb.HealthCheckResponse_SERVING)
	readyCtx, done := context.WithTimeout(context.Background(), 3*time.Second)
	defer done()
	_, err = chargePayment(readyCtx, conn, &pb.ChargeRequest{})
	if status.Code(err) != codes.Unavailable || payment.charges.Load() != 1 {
		t.Fatalf("expected one failed charge, no replay; got %d calls, %v", payment.charges.Load(), err)
	}
}

func TestPaymentChannelRecoversAfterMissingDNSRecord(t *testing.T) {
	dns, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer dns.Close()
	var available atomic.Bool
	var missing atomic.Int32
	available.Store(true)

	go servePaymentDNS(dns, &available, &missing)
	resolver := &net.Resolver{PreferGo: true, Dial: func(ctx context.Context, network, _ string) (net.Conn, error) {
		var dialer net.Dialer
		return dialer.DialContext(ctx, network, dns.LocalAddr().String())
	}}

	start := func(addr string) (*grpc.Server, string) {
		t.Helper()
		listener, err := net.Listen("tcp4", addr)
		if err != nil {
			t.Fatal(err)
		}
		server := grpc.NewServer()
		healthpb.RegisterHealthServer(server, health.NewServer())
		go server.Serve(listener)
		t.Cleanup(server.Stop)
		return server, listener.Addr().String()
	}
	server, address := start("127.0.0.1:0")
	_, port, err := net.SplitHostPort(address)
	if err != nil {
		t.Fatal(err)
	}
	conn, err := newPaymentConn(net.JoinHostPort("payment.test.", port), &net.Dialer{
		Resolver: resolver, Timeout: 2 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	client := healthpb.NewHealthClient(conn)

	waitReady := func() {
		t.Helper()
		ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
		defer cancel()
		conn.Connect()
		for state := conn.GetState(); state != connectivity.Ready; state = conn.GetState() {
			if !conn.WaitForStateChange(ctx, state) {
				t.Fatalf("payment channel did not become ready; last state %s", state)
			}
		}
		ctx, cancelRPC := context.WithTimeout(ctx, time.Second)
		defer cancelRPC()
		resp, err := client.Check(ctx, &healthpb.HealthCheckRequest{})
		if err != nil || resp.GetStatus() != healthpb.HealthCheckResponse_SERVING {
			t.Fatalf("payment health RPC did not serve: %v", err)
		}
	}
	waitReady()

	available.Store(false)
	server.Stop()
	deadline := time.Now().Add(5 * time.Second)
	for missing.Load() == 0 && time.Now().Before(deadline) {
		conn.Connect() // An idle channel may not dial again until it is needed.
		time.Sleep(10 * time.Millisecond)
	}
	if missing.Load() == 0 {
		t.Fatal("expected a transport redial while the DNS record was missing")
	}
	start(address)
	available.Store(true)
	waitReady()
}

func servePaymentDNS(conn net.PacketConn, available *atomic.Bool, missing *atomic.Int32) {
	buf := make([]byte, 512)
	for {
		n, peer, err := conn.ReadFrom(buf)
		if err != nil {
			return
		}
		var query dnsmessage.Message
		if query.Unpack(buf[:n]) != nil || len(query.Questions) != 1 {
			continue
		}
		q := query.Questions[0]
		reply := dnsmessage.Message{Header: dnsmessage.Header{
			ID: query.ID, Response: true, Authoritative: true, RecursionAvailable: true,
		}, Questions: query.Questions}
		if !available.Load() {
			missing.Add(1)
			reply.Header.RCode = dnsmessage.RCodeNameError
		} else if q.Type == dnsmessage.TypeA {
			reply.Answers = []dnsmessage.Resource{{
				Header: dnsmessage.ResourceHeader{Name: q.Name, Class: dnsmessage.ClassINET},
				Body:   &dnsmessage.AResource{A: [4]byte{127, 0, 0, 1}},
			}}
		}
		if data, err := reply.Pack(); err == nil {
			_, _ = conn.WriteTo(data, peer)
		}
	}
}
