// qalby — the awgscale VPN on a computer: the service that holds the tunnel, and
// the command line that asks it.
//
//	qalby daemon            the service (root; systemd or the Windows service manager starts it)
//	qalby up <file | ->     bring the tunnel of this config up
//	qalby down              take it down
//	qalby status            what the tunnel is doing
//	qalby service install | remove   (Windows) register the service, or take it away
//
// The rest is the network's side, done by the client (app/cli, qalby-client): joining by an
// invitation or a key, `qalby up` with no file (the network joined), the location, the
// protection, the route. qalby hands those commands to it as they are.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/qalby-tech/awgscale/app/qalby/control"
	"github.com/qalby-tech/awgscale/app/qalby/tunnel"
)

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	channel := ChannelPath
	if path := os.Getenv("AWGSCALE_SOCKET"); path != "" {
		channel = path
	}
	switch os.Args[1] {
	case "daemon":
		if err := runDaemon(channel); err != nil {
			fail(err)
		}
	case "service":
		if len(os.Args) != 3 {
			usage()
		}
		if err := manageService(os.Args[2]); err != nil {
			fail(err)
		}
	case "up":
		if len(os.Args) == 2 || strings.HasPrefix(os.Args[2], "--") {
			client(os.Args[1:])
		}
		if len(os.Args) != 3 {
			usage()
		}
		text, err := readConf(os.Args[2])
		if err != nil {
			fail(err)
		}
		request := control.Request{Command: control.CommandUp, Conf: text, KillSwitch: os.Getenv("AWGSCALE_KILL_SWITCH") == "1",
			LocalAround: os.Getenv("AWGSCALE_LOCAL_AROUND") != "0"}
		if list := os.Getenv("AWGSCALE_AROUND"); list != "" {
			request.Around = strings.Split(list, ",")
		}
		ask(channel, request)
	case "down":
		ask(channel, control.Request{Command: control.CommandDown})
	case "status":
		ask(channel, control.Request{Command: control.CommandStatus})
	case "-h", "--help", "help":
		usage()
	default:
		client(os.Args[1:])
	}
}

// ClientName is the network's side of the command line (app/cli): next to qalby, or where the
// package puts it.
const ClientName = "qalby-client"

// client runs the network's side with these arguments and leaves with its exit code.
func client(arguments []string) {
	path := clientPath()
	if path == "" {
		fmt.Fprintln(os.Stderr, "qalby: нет "+ClientName+": команды сети не установлены")
		usage()
	}
	os.Exit(runClient(path, arguments))
}

func clientPath() string {
	if self, err := os.Executable(); err == nil {
		beside := filepath.Join(filepath.Dir(self), ClientName+executableSuffix)
		if _, err := os.Stat(beside); err == nil {
			return beside
		}
	}
	if _, err := os.Stat(ClientPackaged); err == nil {
		return ClientPackaged
	}
	return ""
}

// serve runs the service until the channel fails; the tunnel goes down with it.
func serve(channel string) error {
	machine := tunnel.New()
	err := control.Serve(channel, machine)
	machine.Down()
	return err
}

func readConf(path string) (string, error) {
	if path == "-" {
		bytes, err := io.ReadAll(io.LimitReader(os.Stdin, 64<<10))
		return string(bytes), err
	}
	bytes, err := os.ReadFile(path)
	return string(bytes), err
}

func ask(channel string, request control.Request) {
	answer, err := control.Ask(channel, request)
	if err != nil {
		fail(err)
	}
	if !answer.OK {
		fail(fmt.Errorf("%s", answer.Error))
	}
	shown, _ := json.Marshal(answer.Status)
	fmt.Println(string(shown))
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, "qalby:", err)
	os.Exit(1)
}

func usage() {
	fmt.Fprintln(os.Stderr, `usage: qalby <command>

the network
  join <link | vpn://key | file | ->   join by an invitation, or take a connection given by hand
  up                                   bring the joined network up
  down                                 take the tunnel down
  status                               what the tunnel is doing
  net                                  this device in the network
  location [auto | <exit>]             the exits, or where to go out
  protect [auto | <level>]             the protection levels, or this device's own
  route [smart | all]                  what goes through the exits
  autostart [on | off]                 bring the network up when the machine starts
  forget                               leave the network on this device

  --json after a command: the answer for a program

the service
  daemon                               the service itself (root)
  up <file | ->                        bring up the tunnel of a config
  service install | remove             (Windows) register the service, or take it away`)
	os.Exit(2)
}
