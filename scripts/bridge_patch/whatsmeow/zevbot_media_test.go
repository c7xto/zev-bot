package main

import (
	"database/sql"
	"testing"

	_ "github.com/mattn/go-sqlite3"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"google.golang.org/protobuf/proto"
)

// Synthetic paths only (no real media).
const zevbotTestPath = "/o1/v/t62.7118-24/f2/m231/SYNTHETIC.enc?ccb=9-4&oh=01_SYNTH&oe=00000000&_nc_sid=e6ed6c"

func marshal(t *testing.T, m *waProto.Message) []byte {
	t.Helper()
	b, err := proto.Marshal(m)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestZevbotDirectPathFromRawProto(t *testing.T) {
	img := &waProto.Message{ImageMessage: &waProto.ImageMessage{DirectPath: proto.String(zevbotTestPath)}}
	if got := directPathFromRawProto(marshal(t, img)); got != zevbotTestPath {
		t.Fatalf("image: got %q", got)
	}
	doc := &waProto.Message{DocumentWithCaptionMessage: &waProto.FutureProofMessage{Message: &waProto.Message{
		DocumentMessage: &waProto.DocumentMessage{DirectPath: proto.String(zevbotTestPath)}}}}
	eph := &waProto.Message{EphemeralMessage: &waProto.FutureProofMessage{Message: doc}}
	if got := directPathFromRawProto(marshal(t, eph)); got != zevbotTestPath {
		t.Fatalf("ephemeral document with caption: got %q", got)
	}
	for name, raw := range map[string][]byte{
		"empty":          nil,
		"garbage":        []byte{0xff, 0xff, 0xff},
		"text only":      marshal(t, &waProto.Message{Conversation: proto.String("synthetic")}),
		"no slash":       marshal(t, &waProto.Message{ImageMessage: &waProto.ImageMessage{DirectPath: proto.String("v/t62")}}),
		"no direct path": marshal(t, &waProto.Message{ImageMessage: &waProto.ImageMessage{URL: proto.String("https://x.invalid/a")}}),
	} {
		if got := directPathFromRawProto(raw); got != "" {
			t.Fatalf("%s: got %q, want empty (caller keeps the URL path)", name, got)
		}
	}
}

func TestZevbotDirectPathFromTheMessagesTable(t *testing.T) {
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(`CREATE TABLE messages (id TEXT, chat_jid TEXT, raw_proto BLOB)`); err != nil {
		t.Fatal(err)
	}
	img := &waProto.Message{ImageMessage: &waProto.ImageMessage{DirectPath: proto.String(zevbotTestPath)}}
	if _, err := db.Exec(`INSERT INTO messages VALUES ('M1', 'c@s.whatsapp.net', ?), ('M2', 'c@s.whatsapp.net', NULL)`,
		marshal(t, img)); err != nil {
		t.Fatal(err)
	}
	if got := zevbotDirectPath(db, "M1", "c@s.whatsapp.net"); got != zevbotTestPath {
		t.Fatalf("got %q", got)
	}
	for _, id := range []string{"M2", "missing"} {
		if got := zevbotDirectPath(db, id, "c@s.whatsapp.net"); got != "" {
			t.Fatalf("%s: got %q", id, got)
		}
	}
	if zevbotDirectPath(nil, "M1", "c@s.whatsapp.net") != "" {
		t.Fatal("nil db must give empty")
	}
}
