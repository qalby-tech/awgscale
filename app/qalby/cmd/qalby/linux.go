//go:build linux

package main

import (
	"errors"
	"fmt"
	"os"
	"syscall"
)

// ChannelPath is where the service listens; the app knows it too (app/core/src/service.rs).
const ChannelPath = "/run/awgscale/control.sock"

func runDaemon(channel string) error { return serve(channel) }

// On Linux the package's systemd unit is the service.
func manageService(string) error {
	return errors.New("на Linux службой управляет systemd: systemctl enable --now awgscale")
}

// ClientPackaged is where the package puts the network's side of the command line.
const ClientPackaged = "/usr/libexec/awgscale/qalby-client"

const executableSuffix = ""

// runClient becomes the client: its output, its signals and its exit code are the command's own.
func runClient(path string, arguments []string) int {
	err := syscall.Exec(path, append([]string{"qalby"}, arguments...), os.Environ())
	fmt.Fprintln(os.Stderr, "qalby:", err)
	return 1
}
