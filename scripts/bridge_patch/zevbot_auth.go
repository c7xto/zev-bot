package main

// Zev Bot patch (M5), see zevbot_logged_out.go for how patch files reach the build.
//
// Upstream's REST API has no auth: any program, or a web page in a browser on this PC, could send as the bot.
// zevbotGuard in front of every endpoint:
//   - Host must name the loopback interface (a DNS-rebinding page arrives with its own host name);
//   - a request with an Origin header (a browser) is refused;
//   - "Authorization: Bearer <token>" is required, the token being the content of store/bridge_token (created
//     here at the first start, kept after that, never printed). Only GET /api/health answers without it, and
//     then without the account name, so start scripts and the watchdog can still tell "up" from "down".

import (
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// Relative to the bridge's working directory (bridge_data), like store/whatsapp.db.
var zevbotTokenFile = filepath.Join("store", "bridge_token")

var zevbotTokenPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{32,128}$`)

func zevbotLoadToken() (string, error) {
	if b, err := os.ReadFile(zevbotTokenFile); err == nil {
		// The same characters the Python client sends; a BOM or spaces around them (hand edit) are ignored.
		if t := strings.TrimSpace(strings.TrimPrefix(string(b), "\ufeff")); zevbotTokenPattern.MatchString(t) {
			return t, nil
		}
	}
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	t := hex.EncodeToString(raw)
	if err := os.MkdirAll(filepath.Dir(zevbotTokenFile), 0o700); err != nil {
		return "", err
	}
	return t, os.WriteFile(zevbotTokenFile, []byte(t+"\n"), 0o600)
}

func zevbotLoopbackHost(hostport string) bool {
	h, _, err := net.SplitHostPort(hostport)
	if err != nil {
		h = strings.Trim(hostport, "[]")
	}
	ip := net.ParseIP(h)
	return strings.EqualFold(h, "localhost") || (ip != nil && ip.IsLoopback())
}

func zevbotAuthed(r *http.Request, token string) bool {
	got, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	a, b := sha256.Sum256([]byte(got)), sha256.Sum256([]byte(token))
	return ok && token != "" && subtle.ConstantTimeCompare(a[:], b[:]) == 1
}

// zevbotPushName keeps the account name out of an unauthenticated health answer.
func zevbotPushName(r *http.Request, name string) string {
	if r.Header.Get("Authorization") == "" {
		return ""
	}
	return name
}

func zevbotGuard(next http.Handler) http.Handler {
	token, err := zevbotLoadToken()
	if err != nil {
		token = ""
		fmt.Printf("cannot create %s (%v): every request except /api/health is refused\n", zevbotTokenFile, err)
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !zevbotLoopbackHost(r.Host) {
			http.Error(w, "forbidden: Host is not loopback", http.StatusForbidden)
			return
		}
		if _, browser := r.Header["Origin"]; browser {
			http.Error(w, "forbidden: browser requests are refused", http.StatusForbidden)
			return
		}
		openHealth := r.URL.Path == "/api/health" && r.Method == http.MethodGet && r.Header.Get("Authorization") == ""
		if !openHealth && !zevbotAuthed(r, token) {
			http.Error(w, "unauthorized: send 'Authorization: Bearer <token>', the token is the content of "+
				"bridge_data/store/bridge_token", http.StatusUnauthorized)
			return
		}
		next.ServeHTTP(w, r)
	})
}
