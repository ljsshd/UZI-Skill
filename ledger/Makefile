.PHONY: build test vet fmt run-server audit migrate-up sqlc

build:
	go build ./...

test:
	go test ./...

vet:
	go vet ./...

fmt:
	gofmt -w cmd internal

run-server:
	go run ./cmd/server

audit:
	go run ./cmd/ledgerctl import audit --file $(FILE)

migrate-up:
	goose -dir db/migrations postgres "$$DATABASE_URL" up

sqlc:
	sqlc generate
