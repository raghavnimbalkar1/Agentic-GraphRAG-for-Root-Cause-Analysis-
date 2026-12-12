# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM golang:1.25.6-alpine@sha256:98e6cffc31ccc44c7c15d83df1d69891efee8115a5bb7ede2bf30a38af3e3c92 AS builder
ARG TARGETOS
ARG TARGETARCH
WORKDIR /src
RUN apk add --no-cache patch
COPY --from=boutique /go.mod /go.sum ./
RUN go mod download
COPY --from=boutique / ./
COPY checkout.patch payment_connection.go payment_connection_test.go /patch/
RUN patch -p1 -i /patch/checkout.patch && cp /patch/*.go ./
RUN go test -mod=readonly -count=1 ./...
RUN GOOS=${TARGETOS} GOARCH=${TARGETARCH} CGO_ENABLED=0 go build -mod=readonly -trimpath -ldflags="-s -w" -o /checkoutservice .

FROM us-central1-docker.pkg.dev/google-samples/microservices-demo/checkoutservice:v0.10.5@sha256:403f4056479bcf2d36a865bf037ba2de0f84a60408519cee1b80e705e99f622a
COPY --from=builder /checkoutservice /src/checkoutservice
