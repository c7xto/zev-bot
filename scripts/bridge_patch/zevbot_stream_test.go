package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func zevbotShortServer(h http.HandlerFunc) *httptest.Server {
	srv := httptest.NewUnstartedServer(h)
	srv.Config.ReadTimeout = 200 * time.Millisecond
	srv.Config.WriteTimeout = 200 * time.Millisecond
	srv.Start()
	return srv
}

func TestZevbotStreamOutlivesTheServerWriteTimeout(t *testing.T) {
	srv := zevbotShortServer(func(w http.ResponseWriter, r *http.Request) {
		w = zevbotStream(w)
		flusher, ok := w.(http.Flusher)
		if !ok {
			t.Error("no flusher")
			return
		}
		for i := 0; i < 8; i++ {
			fmt.Fprintf(w, "ping %d\n", i)
			flusher.Flush()
			time.Sleep(100 * time.Millisecond)
		}
	})
	defer srv.Close()
	resp, err := http.Get(srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil || strings.Count(string(body), "ping") != 8 {
		t.Fatalf("stream cut: %d of 8 pings, err=%v", strings.Count(string(body), "ping"), err)
	}
}

func TestZevbotStreamLeavesTheLimitOnOtherEndpoints(t *testing.T) {
	srv := zevbotShortServer(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(400 * time.Millisecond)
		fmt.Fprint(w, "late")
	})
	defer srv.Close()
	resp, err := http.Get(srv.URL)
	if err != nil {
		return // cut before the headers: the limit applies
	}
	defer resp.Body.Close()
	if body, err := io.ReadAll(resp.Body); err == nil && string(body) == "late" {
		t.Fatal("the server's write limit no longer applies")
	}
}
