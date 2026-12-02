.PHONY: run build vet clean

run:
	go run ./cmd/poc

build:
	go build -o bin/poc ./cmd/poc

vet:
	go vet ./...

clean:
	rm -rf bin
