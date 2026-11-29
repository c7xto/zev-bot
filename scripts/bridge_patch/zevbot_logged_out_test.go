package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func useTempPaths(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	oldM, oldQ := loggedOutMarker, needsQrFile
	loggedOutMarker = filepath.Join(root, "bridge_data", "store", "LOGGED_OUT")
	needsQrFile = filepath.Join(root, "state", "needs_qr")
	t.Cleanup(func() { loggedOutMarker, needsQrFile = oldM, oldQ })
	return root
}

func TestLoggedOutMarkerWriteAndClear(t *testing.T) {
	useTempPaths(t)
	clearLoggedOut() // nothing there: no panic, no error
	markLoggedOut("events.LoggedOut")
	b, err := os.ReadFile(loggedOutMarker)
	if err != nil {
		t.Fatalf("marker not written: %v", err)
	}
	if !strings.HasPrefix(string(b), "events.LoggedOut ") || !strings.Contains(string(b), zevbotPatchID) {
		t.Fatalf("unexpected marker content %q", string(b))
	}
	markLoggedOut("qr_pairing") // overwrites, never appends
	b, _ = os.ReadFile(loggedOutMarker)
	if !strings.HasPrefix(string(b), "qr_pairing ") || strings.Count(string(b), "\n") != 1 {
		t.Fatalf("unexpected marker content %q", string(b))
	}
	clearLoggedOut()
	if _, err := os.Stat(loggedOutMarker); !os.IsNotExist(err) {
		t.Fatalf("marker not removed: %v", err)
	}
}

func TestLoggedOutMarkerClearAlsoRemovesNeedsQr(t *testing.T) {
	useTempPaths(t)
	markLoggedOut("events.LoggedOut")
	_ = os.MkdirAll(filepath.Dir(needsQrFile), 0o700)
	if err := os.WriteFile(needsQrFile, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	clearLoggedOut() // a successful pairing / Connected with a device ID / startup with a device ID
	for _, f := range []string{loggedOutMarker, needsQrFile} {
		if _, err := os.Stat(f); !os.IsNotExist(err) {
			t.Fatalf("%s not removed: %v", f, err)
		}
	}
}

func TestLoggedOutMarkerPatchIDIsStable(t *testing.T) {
	// the PowerShell scripts search the binary for exactly this text
	if zevbotPatchID != "zevbot-bridge-patch-v2" {
		t.Fatalf("zevbotPatchID changed to %q: update _boot_common.ps1 (Test-BridgePatched)", zevbotPatchID)
	}
}
