package main

// Zev Bot patch (M3), see zevbot_logged_out.go for how patch files reach the build.
//
// The server's WriteTimeout (5 minutes, kept for every other endpoint) is a limit on the WHOLE response, so it cut
// the bot's event stream every 5 minutes. The stream handler writes through zevbotStream instead, which moves the
// write deadline forward before every write: a healthy stream is never cut, and a client that stops reading is
// still dropped zevbotStreamWriteLimit after its buffer fills.

import (
	"fmt"
	"net/http"
	"time"
)

var zevbotStreamWriteLimit = time.Minute

type zevbotStreamWriter struct {
	http.ResponseWriter
	rc *http.ResponseController
}

func zevbotStream(w http.ResponseWriter) http.ResponseWriter {
	s := &zevbotStreamWriter{w, http.NewResponseController(w)}
	if err := s.extend(); err != nil {
		fmt.Printf("event stream: cannot move the write deadline (%v); the server's limit applies\n", err)
	}
	return s
}

func (s *zevbotStreamWriter) extend() error {
	return s.rc.SetWriteDeadline(time.Now().Add(zevbotStreamWriteLimit))
}

func (s *zevbotStreamWriter) Write(b []byte) (int, error) {
	_ = s.extend()
	return s.ResponseWriter.Write(b)
}

func (s *zevbotStreamWriter) Flush() {
	_ = s.extend()
	_ = s.rc.Flush()
}
