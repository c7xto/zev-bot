package main

// zevbot patch (I1), copied in by scripts/build_bridge_patched.ps1 (the submodule is never edited).
//
// Media download with the message's REAL DirectPath. Upstream rebuilds the direct path from the CDN URL
// (extractDirectPathFromURL), which loses or mangles the signed query on /o1/ media and makes WhatsApp's CDN answer
// 403; the bridge then waits 45 s for a media retry from the sender's phone that usually never comes. The message
// itself carries the exact DirectPath whatsmeow needs: it is read here from the stored raw_proto (the marshalled
// *waProto.Message, batch alpha N2). When there is no raw_proto (rows older than that column) the URL-derived path
// is used as before.
//
// This file needs the whatsmeow module, so it lives in bridge_patch/whatsmeow/ and is tested by the patched build
// (go test -run TestZevbotDirectPath), not by the module-free test of bridge_patch/*.go.

import (
	"database/sql"

	waProto "go.mau.fi/whatsmeow/binary/proto"
	"google.golang.org/protobuf/proto"
)

// zevbotDirectPath returns the DirectPath stored in the message's raw_proto, or "" (then the caller keeps its
// URL-derived path).
func zevbotDirectPath(db *sql.DB, messageID, chatJID string) string {
	if db == nil {
		return ""
	}
	var raw []byte
	if err := db.QueryRow(`SELECT raw_proto FROM messages WHERE id = ? AND chat_jid = ?`, messageID, chatJID).Scan(&raw); err != nil {
		return ""
	}
	return directPathFromRawProto(raw)
}

func directPathFromRawProto(raw []byte) string {
	if len(raw) == 0 {
		return ""
	}
	var m waProto.Message
	if err := proto.Unmarshal(raw, &m); err != nil {
		return ""
	}
	return directPathOf(&m, 0)
}

// directPathOf finds the media sub-message (image, document, audio, video, sticker), unwrapping the envelopes a
// stored message can have. depth bounds the unwrapping (a malformed proto cannot recurse forever).
func directPathOf(m *waProto.Message, depth int) string {
	if m == nil || depth > 4 {
		return ""
	}
	for _, inner := range []*waProto.Message{
		m.GetEphemeralMessage().GetMessage(),
		m.GetViewOnceMessage().GetMessage(),
		m.GetViewOnceMessageV2().GetMessage(),
		m.GetViewOnceMessageV2Extension().GetMessage(),
		m.GetDocumentWithCaptionMessage().GetMessage(),
		m.GetDeviceSentMessage().GetMessage(),
	} {
		if inner != nil {
			if p := directPathOf(inner, depth+1); p != "" {
				return p
			}
		}
	}
	var p string
	switch {
	case m.GetImageMessage() != nil:
		p = m.GetImageMessage().GetDirectPath()
	case m.GetDocumentMessage() != nil:
		p = m.GetDocumentMessage().GetDirectPath()
	case m.GetAudioMessage() != nil:
		p = m.GetAudioMessage().GetDirectPath()
	case m.GetVideoMessage() != nil:
		p = m.GetVideoMessage().GetDirectPath()
	case m.GetStickerMessage() != nil:
		p = m.GetStickerMessage().GetDirectPath()
	}
	if len(p) == 0 || p[0] != '/' { // whatsmeow refuses a path without the leading slash
		return ""
	}
	return p
}
