package main

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func zevbotTestGuard(t *testing.T) (http.Handler, string) {
	t.Helper()
	zevbotTokenFile = filepath.Join(t.TempDir(), "store", "bridge_token")
	h := zevbotGuard(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("ok:" + zevbotPushName(r, "Name")))
	}))
	b, err := os.ReadFile(zevbotTokenFile)
	if err != nil {
		t.Fatalf("no token file: %v", err)
	}
	return h, strings.TrimSpace(string(b))
}

func zevbotAsk(h http.Handler, method, path, host, auth string, origin ...string) (int, string) {
	r := httptest.NewRequest(method, "http://127.0.0.1:8080"+path, nil)
	r.Host = host
	if auth != "" {
		r.Header.Set("Authorization", auth)
	}
	for _, o := range origin {
		r.Header.Set("Origin", o)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w.Code, w.Body.String()
}

func TestZevbotAuthToken(t *testing.T) {
	h, token := zevbotTestGuard(t)
	if len(token) != 64 {
		t.Fatalf("token length %d", len(token))
	}
	for _, path := range []string{"/api/send", "/api/events/stream", "/api/download_bytes", "/api/qr", "/metrics"} {
		for _, auth := range []string{"", "Bearer wrong", token, "Bearer " + token + "x"} {
			code, body := zevbotAsk(h, "POST", path, "127.0.0.1:8080", auth)
			if code != 401 || !strings.Contains(body, "bridge_token") || strings.Contains(body, token) {
				t.Fatalf("%s with %d-char header: %d %q", path, len(auth), code, body)
			}
		}
		if code, _ := zevbotAsk(h, "POST", path, "127.0.0.1:8080", "Bearer "+token); code != 200 {
			t.Fatalf("%s with the token: %d", path, code)
		}
	}
	again, err := zevbotLoadToken()
	if err != nil || again != token {
		t.Fatal("the token is not kept across starts")
	}
}

func TestZevbotAuthOpenHealthIsMinimal(t *testing.T) {
	h, token := zevbotTestGuard(t)
	if code, body := zevbotAsk(h, "GET", "/api/health", "127.0.0.1:8080", ""); code != 200 || body != "ok:" {
		t.Fatalf("open health: %d %q", code, body)
	}
	if code, body := zevbotAsk(h, "GET", "/api/health", "127.0.0.1:8080", "Bearer "+token); code != 200 || body != "ok:Name" {
		t.Fatalf("health with token: %d %q", code, body)
	}
	for _, c := range [][2]string{{"POST", ""}, {"GET", "Bearer wrong"}} {
		if code, _ := zevbotAsk(h, c[0], "/api/health", "127.0.0.1:8080", c[1]); code != 401 {
			t.Fatalf("health %s %q: %d", c[0], c[1], code)
		}
	}
}

func TestZevbotAuthHostAndOrigin(t *testing.T) {
	h, token := zevbotTestGuard(t)
	auth := "Bearer " + token
	for _, host := range []string{"127.0.0.1:8081", "localhost:8080", "[::1]:8080", "127.0.0.1"} {
		if code, _ := zevbotAsk(h, "POST", "/api/send", host, auth); code != 200 {
			t.Fatalf("host %q: %d", host, code)
		}
	}
	for _, host := range []string{"evil.example:8080", "192.168.1.10:8080", "0.0.0.0:8080", ""} {
		for _, path := range []string{"/api/send", "/api/health"} {
			if code, _ := zevbotAsk(h, "GET", path, host, auth); code != 403 {
				t.Fatalf("host %q %s: %d", host, path, code)
			}
		}
	}
	for _, origin := range []string{"http://evil.example", "null", "http://127.0.0.1:8080"} {
		for _, path := range []string{"/api/send", "/api/health"} {
			if code, _ := zevbotAsk(h, "GET", path, "127.0.0.1:8080", auth, origin); code != 403 {
				t.Fatalf("origin %q %s: %d", origin, path, code)
			}
		}
	}
}

func TestZevbotAuthHandEditedToken(t *testing.T) {
	zevbotTokenFile = filepath.Join(t.TempDir(), "bridge_token")
	good := strings.Repeat("0f", 32)
	for _, c := range []struct {
		file string
		kept bool
	}{{"\ufeff" + good + " \r\n", true}, {"two words " + good, false}} {
		if err := os.WriteFile(zevbotTokenFile, []byte(c.file), 0o600); err != nil {
			t.Fatal(err)
		}
		got, err := zevbotLoadToken()
		if err != nil || (got == good) != c.kept || strings.ContainsAny(got, " \ufeff") {
			t.Fatalf("kept=%v: %d chars, %v", c.kept, len(got), err)
		}
	}
}
