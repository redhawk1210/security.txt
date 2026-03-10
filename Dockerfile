# Stage 1: Build Go analyzer
FROM golang:1.22-alpine AS go-builder
WORKDIR /build
COPY analyzer/go.mod .
RUN go mod download
COPY analyzer/main.go .
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -ldflags="-s -w" -o /analyzer .

# Stage 2: Python runtime
FROM python:3.11-slim
WORKDIR /app

# Copy Go binary
COPY --from=go-builder /analyzer /app/bin/analyzer
RUN chmod +x /app/bin/analyzer

# Install Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy Python source
COPY main.py .
COPY bot/ bot/

# Create tmp directory
RUN mkdir -p /app/tmp

# Render.com sets PORT env var
ENV PORT=4000
ENV PYTHONUNBUFFERED=1
ENV PYTHONOPTIMIZE=1

# Go runtime memory limits (Go 1.19+)
ENV GOMAXPROCS=2
ENV GOMEMLIMIT=200MiB

CMD ["python", "main.py"]
