# Deployment

`open-mind` is a single long-running process. `[server]` in `config.toml` sets
host and port (default `127.0.0.1:8765`), and both launchers below read it from
there — there is no port on the command line to drift out of sync.

## systemd host

```bash
sudo cp deploy/openmind.service /etc/systemd/system/
sudoedit /etc/systemd/system/openmind.service    # fix WorkingDirectory + ExecStart
sudo systemctl daemon-reload
sudo systemctl enable --now open-mind
journalctl -u open-mind -f
```

## Container without an init system

PID 1 is the agent runtime, so nothing restarts a crashed process. Use the
keepalive loop:

```bash
nohup deploy/openmind-supervisor.sh >> openmind-server.out 2>&1 &
```

A container restart still kills it — the loop only covers a crashed server, not
a new container. To stop: kill the supervisor pid, then the server pid.

## Check it is alive

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
```

`200` means serving. `GET /health` is **not** a route on this version — it
returns 404 even when the server is healthy.
