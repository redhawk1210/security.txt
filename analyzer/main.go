package main

import (
	"bufio"
	"crypto/tls"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Result represents a classified security.txt finding
type Result struct {
	Domain     string `json:"domain"`
	Tier       string `json:"tier"` // bounty, vdp, maybe, trash
	Contact    string `json:"contact"`
	Policy     string `json:"policy"`
	Hiring     string `json:"hiring"`
	Expires    string `json:"expires"`
	Encryption string `json:"encryption"`
	Raw        string `json:"raw"`
}

// Classification keywords
var bountyKeywords = []string{
	"bounty", "reward", "compensation", "payout", "hall of fame",
	"bug bounty", "security reward", "monetary",
	"hackerone.com", "bugcrowd.com", "intigriti.com", "yeswehack.com",
	"synack.com", "cobalt.io", "federacy.com", "huntr.dev",
	"immunefi.com", "openbugbounty.org", "yogosha.com",
}

var vdpKeywords = []string{
	"responsible disclosure", "vulnerability disclosure",
	"coordinated disclosure", "vdp", "security policy",
	"report a vulnerability", "report vulnerability",
	"security researchers", "disclosure policy",
	"report a security issue", "report security",
}

var skipKeywords = []string{
	"do not test", "no bounty", "no reward", "will not pay",
	"not authorized", "legal action", "prosecute",
	"do not attempt", "unauthorized access",
}

var userAgents = []string{
	"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
	"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
	"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
	"Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
	"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:121.0) Gecko/20100101 Firefox/121.0",
}

// Counters
var (
	totalScanned  int64
	totalDomains  int64
	bountyCount   int64
	vdpCount      int64
	maybeCount    int64
	dupSkipped    int64
	expiredCount  int64
	stopRequested int32
)

// Date formats for parsing Expires field (security.txt uses ISO 8601 / RFC 3339)
var expiresFormats = []string{
	time.RFC3339,
	"2006-01-02T15:04:05Z07:00",
	"2006-01-02T15:04:05",
	"2006-01-02 15:04:05",
	"2006-01-02",
	"January 2, 2006",
	"Jan 2, 2006",
	"02/01/2006",
}

// isExpired checks if an Expires value is in the past.
// Returns true if expired, false if not expired OR if we can't parse the date.
// Empty expires = not expired (keep it, user will check manually).
func isExpired(expiresStr string) bool {
	expiresStr = strings.TrimSpace(expiresStr)
	if expiresStr == "" {
		return false // no expires = keep it
	}

	// Try IST (UTC+5:30) as reference timezone
	ist := time.FixedZone("IST", 5*3600+30*60)
	nowIST := time.Now().In(ist)

	for _, layout := range expiresFormats {
		t, err := time.Parse(layout, expiresStr)
		if err == nil {
			// Convert parsed time to IST for comparison
			tIST := t.In(ist)
			return tIST.Before(nowIST)
		}
	}

	// Could not parse — keep it (don't filter what we can't understand)
	return false
}

// Deduplication map
var seenDomains sync.Map

func randomUA() string {
	return userAgents[rand.Intn(len(userAgents))]
}

// cleanDomain strips protocol, path, port, whitespace from a domain string
func cleanDomain(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" || strings.HasPrefix(s, "#") {
		return ""
	}
	// Remove protocol
	s = strings.TrimPrefix(s, "https://")
	s = strings.TrimPrefix(s, "http://")
	// Remove path
	if idx := strings.Index(s, "/"); idx != -1 {
		s = s[:idx]
	}
	// Remove port
	if host, _, err := net.SplitHostPort(s); err == nil {
		s = host
	}
	s = strings.ToLower(strings.TrimSpace(s))
	// Basic validation
	if !strings.Contains(s, ".") || len(s) < 4 {
		return ""
	}
	return s
}

// extractField extracts a field value from security.txt content
func extractField(content, field string) string {
	fieldLower := strings.ToLower(field)
	for _, line := range strings.Split(content, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(strings.ToLower(trimmed), fieldLower+":") {
			val := strings.TrimSpace(trimmed[len(field)+1:])
			return val
		}
	}
	return ""
}

// classify determines the tier based on content analysis
func classify(content string) string {
	lower := strings.ToLower(content)

	// Skip HTML
	if strings.Contains(lower, "<!doctype") || strings.Contains(lower, "<html") {
		return "trash"
	}

	// Skip if contains skip keywords
	for _, kw := range skipKeywords {
		if strings.Contains(lower, kw) {
			return "trash"
		}
	}

	// Check for bounty keywords
	hasBounty := false
	for _, kw := range bountyKeywords {
		if strings.Contains(lower, kw) {
			hasBounty = true
			break
		}
	}
	if hasBounty {
		return "bounty"
	}

	// Check for VDP keywords
	hasVDP := false
	for _, kw := range vdpKeywords {
		if strings.Contains(lower, kw) {
			hasVDP = true
			break
		}
	}

	contact := extractField(content, "Contact")
	policy := extractField(content, "Policy")

	if hasVDP && (policy != "" || contact != "") {
		return "vdp"
	}

	// Has both contact and policy — maybe
	if contact != "" && policy != "" {
		return "maybe"
	}

	// Has just contact — still maybe
	if contact != "" {
		return "maybe"
	}

	return "trash"
}

// fetchSecurityTxt fetches and analyzes security.txt for a domain
func fetchSecurityTxt(client *http.Client, domain string) *Result {
	url := fmt.Sprintf("https://%s/.well-known/security.txt", domain)

	req, err := http.NewRequest("GET", url, nil)
	if err != nil {
		return nil
	}
	req.Header.Set("User-Agent", randomUA())
	req.Header.Set("Accept", "text/plain, text/*")

	resp, err := client.Do(req)
	if err != nil {
		// Try HTTP fallback
		url = fmt.Sprintf("http://%s/.well-known/security.txt", domain)
		req, err = http.NewRequest("GET", url, nil)
		if err != nil {
			return nil
		}
		req.Header.Set("User-Agent", randomUA())
		resp, err = client.Do(req)
		if err != nil {
			return nil
		}
	}
	defer resp.Body.Close()

	if resp.StatusCode != 200 {
		// Drain body to reuse connection, but limit read
		io.Copy(io.Discard, io.LimitReader(resp.Body, 512))
		return nil
	}

	// Read body — limit to 10KB (security.txt files are tiny, 1-2KB typically)
	limitedReader := io.LimitReader(resp.Body, 10*1024)
	scanner := bufio.NewScanner(limitedReader)
	scanner.Buffer(make([]byte, 0, 4096), 10*1024)
	var builder strings.Builder
	builder.Grow(2048) // pre-allocate reasonable size
	lineCount := 0
	for scanner.Scan() {
		builder.WriteString(scanner.Text())
		builder.WriteString("\n")
		lineCount++
		if lineCount > 100 { // safety limit — 100 lines is plenty
			break
		}
	}
	content := builder.String()

	if len(strings.TrimSpace(content)) < 10 {
		return nil
	}

	// Check if content looks like security.txt (has Contact: field typically)
	lower := strings.ToLower(content)
	hasSecurityFields := strings.Contains(lower, "contact:") ||
		strings.Contains(lower, "policy:") ||
		strings.Contains(lower, "encryption:") ||
		strings.Contains(lower, "hiring:") ||
		strings.Contains(lower, "expires:")

	// Also check for bounty/vdp keywords even without standard fields
	hasBountyOrVDP := false
	for _, kw := range bountyKeywords {
		if strings.Contains(lower, kw) {
			hasBountyOrVDP = true
			break
		}
	}
	if !hasBountyOrVDP {
		for _, kw := range vdpKeywords {
			if strings.Contains(lower, kw) {
				hasBountyOrVDP = true
				break
			}
		}
	}

	if !hasSecurityFields && !hasBountyOrVDP {
		return nil
	}

	tier := classify(content)
	if tier == "trash" {
		return nil
	}

	// Check if security.txt is expired
	expiresVal := extractField(content, "Expires")
	if isExpired(expiresVal) {
		atomic.AddInt64(&expiredCount, 1)
		return nil // Skip expired entries — don't send to Python/Telegram
	}

	// Trim raw content to max 1KB for output (save memory on Python side)
	rawContent := content
	if len(rawContent) > 1024 {
		rawContent = rawContent[:1024] + "\n... (truncated)"
	}

	return &Result{
		Domain:     domain,
		Tier:       tier,
		Contact:    extractField(content, "Contact"),
		Policy:     extractField(content, "Policy"),
		Hiring:     extractField(content, "Hiring"),
		Expires:    expiresVal,
		Encryption: extractField(content, "Encryption"),
		Raw:        rawContent,
	}
}

func main() {
	workers := flag.Int("workers", 25, "Number of concurrent workers (default 25 for 512MB)")
	timeout := flag.Int("timeout", 5, "HTTP timeout in seconds")
	flag.Parse()

	// Handle graceful shutdown
	sigChan := make(chan os.Signal, 1)
	signal.Notify(sigChan, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		<-sigChan
		atomic.StoreInt32(&stopRequested, 1)
		fmt.Fprintln(os.Stderr, "[STOP] Graceful shutdown requested...")
	}()

	// HTTP client with memory-optimized transport
	transport := &http.Transport{
		TLSClientConfig:       &tls.Config{InsecureSkipVerify: true},
		MaxIdleConns:          *workers,
		MaxIdleConnsPerHost:   2,
		MaxConnsPerHost:       5,
		IdleConnTimeout:       15 * time.Second,
		DisableKeepAlives:     false,
		ResponseHeaderTimeout: time.Duration(*timeout) * time.Second,
		DialContext: (&net.Dialer{
			Timeout:   time.Duration(*timeout) * time.Second,
			KeepAlive: 15 * time.Second,
		}).DialContext,
	}
	client := &http.Client{
		Timeout:   time.Duration(*timeout) * time.Second,
		Transport: transport,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 3 {
				return fmt.Errorf("too many redirects")
			}
			return nil
		},
	}

	// Read domains from stdin — smaller channel buffer
	domains := make(chan string, *workers)
	go func() {
		scanner := bufio.NewScanner(os.Stdin)
		for scanner.Scan() {
			if atomic.LoadInt32(&stopRequested) == 1 {
				break
			}
			domain := cleanDomain(scanner.Text())
			if domain == "" {
				continue
			}

			// Deduplication — skip already seen domains
			if _, loaded := seenDomains.LoadOrStore(domain, struct{}{}); loaded {
				atomic.AddInt64(&dupSkipped, 1)
				continue
			}

			atomic.AddInt64(&totalDomains, 1)
			
			// Periodic cleanup for mega scans (10M+ domains)
			// Clear dedup map every 1M domains to prevent memory growth
			// Trade-off: Allows some duplicates after 1M, but prevents OOM
			if atomic.LoadInt64(&totalDomains)%1000000 == 0 {
				seenDomains = sync.Map{}
				fmt.Fprintf(os.Stderr, "[MEMORY] Cleared dedup map at %d domains\n", atomic.LoadInt64(&totalDomains))
			}
			
			domains <- domain
		}
		close(domains)
	}()

	// Output mutex for JSON lines
	var outputMu sync.Mutex
	encoder := json.NewEncoder(os.Stdout)

	// Worker pool
	var wg sync.WaitGroup
	for i := 0; i < *workers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for domain := range domains {
				if atomic.LoadInt32(&stopRequested) == 1 {
					return
				}
				result := fetchSecurityTxt(client, domain)
				scanned := atomic.AddInt64(&totalScanned, 1)

				if result != nil {
					switch result.Tier {
					case "bounty":
						atomic.AddInt64(&bountyCount, 1)
					case "vdp":
						atomic.AddInt64(&vdpCount, 1)
					case "maybe":
						atomic.AddInt64(&maybeCount, 1)
					}

					outputMu.Lock()
					encoder.Encode(result)
					os.Stdout.Sync()
					outputMu.Unlock()
				}

				// Progress every 500 domains
				if scanned%500 == 0 {
					total := atomic.LoadInt64(&totalDomains)
					b := atomic.LoadInt64(&bountyCount)
					v := atomic.LoadInt64(&vdpCount)
					m := atomic.LoadInt64(&maybeCount)
					d := atomic.LoadInt64(&dupSkipped)
					e := atomic.LoadInt64(&expiredCount)
					fmt.Fprintf(os.Stderr, "[PROGRESS] %d/%d scanned | 🔥 bounty:%d | ✅ vdp:%d | ⚠️ maybe:%d | 🔄 dup_skipped:%d | ⏰ expired:%d\n",
						scanned, total, b, v, m, d, e)
					
					// Force GC every 10K scans to keep memory stable
					if scanned%10000 == 0 {
						runtime.GC()
					}
				}
			}
		}()
	}

	wg.Wait()

	// Close idle connections to free memory
	transport.CloseIdleConnections()

	// Final stats
	b := atomic.LoadInt64(&bountyCount)
	v := atomic.LoadInt64(&vdpCount)
	m := atomic.LoadInt64(&maybeCount)
	d := atomic.LoadInt64(&dupSkipped)
	e := atomic.LoadInt64(&expiredCount)
	total := atomic.LoadInt64(&totalScanned)
	fmt.Fprintf(os.Stderr, "[DONE] %d scanned | 🔥 bounty:%d | ✅ vdp:%d | ⚠️ maybe:%d | 🔄 dup_skipped:%d | ⏰ expired:%d\n", total, b, v, m, d, e)
}
