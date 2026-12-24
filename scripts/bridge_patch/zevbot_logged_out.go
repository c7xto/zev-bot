package main

// zevbot patch, copied in by scripts/build_bridge_patched.ps1 (the submodule is never edited). Every build path
// goes through that script (start_bridge.ps1 calls it); the scripts refuse a binary without zevbotPatchID.
//
// store/LOGGED_OUT is the ONLY logout signal the zevbot watchdog and start_all trust. It is written by exactly
// two places in main.go: whatsmeow's *events.LoggedOut handler, and a QR pairing request (only reached when the
// device store has no ID). It is removed, together with the repo's state/needs_qr, on a successful pairing, on
// *events.Connected with a device ID, and at startup when the device store has an ID (a stale marker).
// logged_in=false from /api/health is never a logout: whatsmeow clears it on any stream error (503 included).

import (
	"os"
	"path/filepath"
	"time"
)

// zevbotPatchID is searched for in bin/whatsapp-bridge.exe by build_bridge_patched.ps1, start_bridge.ps1 and
// start_all: a binary without it is an unpatched bridge and is refused. It is written into the marker so the
// linker keeps it.
var zevbotPatchID = "zevbot-bridge-patch-v2"

// Relative to the bridge's working directory (bridge_data), like store/whatsapp.db.
var loggedOutMarker = filepath.Join("store", "LOGGED_OUT")

// The repo's state/needs_qr (bridge_data sits in the repo root), cleared once the device is paired again.
var needsQrFile = filepath.Join("..", "state", "needs_qr")

func markLoggedOut(reason string) {
	_ = os.MkdirAll(filepath.Dir(loggedOutMarker), 0o700)
	_ = os.WriteFile(loggedOutMarker,
		[]byte(reason+" "+time.Now().UTC().Format(time.RFC3339)+" "+zevbotPatchID+"\n"), 0o600)
}

func clearLoggedOut() {
	_ = os.Remove(loggedOutMarker)
	_ = os.Remove(needsQrFile)
}
