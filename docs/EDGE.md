# One door: the edge app

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

Every service in the stack wants to be reachable from your browser: the dashboard,
the runtime API, Home Assistant, and MQTT if you want to poke at topics from
JavaScript. Instead of publishing a port per service, the `edge` app puts
[Caddy](https://caddyserver.com) in front of all of them on **one** published port
and picks the service by the **Host header**.

```
                       one published port (TB_EDGE_PORT, default 8099)
                                        |
   http://api.localhost:8099/rapi/health|        Caddy (container: thermobench-edge)
   http://sim.localhost:8099/           |                 |
   http://ha.localhost:8099/            |        +--------+---------+----------+
   ws://mqtt.localhost:8099/mqtt        |        |        |         |          |
                                        v        v        v         v          v
                                            runtime  simulator  Home    mosquitto
                                            agent             Assistant  9001 (ws)
```

Inside the stack nothing changes: containers keep talking to `simulator:8080`,
`mosquitto:1883` (plain TCP), `homeassistant:8123`, `thermobench-runtime:8090` on
the compose network. The edge is only the outside door.

## Deploy it

```bash
bin/tbctl deploy edge          # it is part of the default set: bin/tbctl deploy
bin/tbctl routes               # the host map, with a live probe per route
bin/tbctl edge reload          # apply an edited Caddyfile (no rebuild, no restart)
```

`bin/tbctl routes` prints one line per route and asks Caddy for each of them, so a
broken upstream (an app that is not deployed, a container that is still starting)
shows up immediately:

```
edge: http://localhost:8099   (domain localhost, port 8099)
  api.localhost  -> runtime API (/rapi/*, Swagger UI at /rapi/docs)  [200]
  ha.localhost   -> Home Assistant (also its websocket API)         [200]
  mqtt.localhost -> MQTT over WebSocket (subprotocol mqtt, path /mqtt) [-]
  sim.localhost  -> simulator dashboard and REST API                 [200]
forward port 8099 to this host and open the names above
```

MQTT shows `-` because an HTTP probe cannot open a WebSocket; everything else
reports the status code you would see in the browser.

## Reach it from your machine

Forward the edge port — that is the one a browser needs:

```bash
ssh -N -L 8099:localhost:8099 gume@<host>
```

The edge is not the only published port, though. `bin/tbctl` and `curl` talk to the
runtime API on **8091** (`TB_RUNTIME_PORT`), which exists before any app does and
therefore cannot be replaced by the door. If you want both your browser and the
tooling, forward both:

```bash
ssh -N -L 8099:localhost:8099 -L 8091:localhost:8091 gume@<host>
```

The agent's own listener is 8090 and Caddy's is 80 — both **inside** their
containers, never published, never forwarded.

Then open, in the browser on your side:

| URL | what |
|---|---|
| `http://sim.localhost:8099/` | dashboard (plant drawing, components, trends) |
| `http://api.localhost:8099/rapi/docs` | runtime API, Swagger UI |
| `http://ha.localhost:8099/` | Home Assistant |
| `ws://mqtt.localhost:8099/mqtt` | MQTT over WebSocket |

`*.localhost` resolves to `127.0.0.1` in Chrome, Edge and Firefox without a hosts
file entry. If your browser is old or you use another name, add the lines once:

```
# Windows: C:\Windows\System32\drivers\etc\hosts   (as administrator)
# Linux/macOS: /etc/hosts
127.0.0.1 api.localhost sim.localhost ha.localhost mqtt.localhost
```

`bin/tbctl` keeps working through the plain ports if you forward them as well
(`TB_RUNTIME_URL`), so nothing about the existing workflow changes — the edge is
an addition, not a replacement.

## Use your own domain

Set `TB_EDGE_DOMAIN` on the target (in `config/tb.env`) and deploy again:

```bash
TB_EDGE_DOMAIN=house.lan        # -> api.house.lan:8099, sim.house.lan:8099, ...
```

Point `*.house.lan` at the host in your DNS (or in the hosts file of the machine
that browses it). One label in front of the domain is all the routing needs; the
names are `api`, `sim`, `ha` and `mqtt` (see `apps/edge/app.json`).

The edge serves plain HTTP on purpose: these requests come through a tunnel, and
another TLS terminator in front (Caddy, Traefik, a reverse proxy you already run)
works unchanged. If you terminate TLS in the edge itself, change the site
addresses in `apps/edge/Caddyfile` from `http://api.{$TB_EDGE_DOMAIN}` to
`api.{$TB_EDGE_DOMAIN}`, publish 443 too, and drop `auto_https off`.

## MQTT over WebSocket

The broker listens twice: `1883` for the containers (plain MQTT, what the
simulator, the bridge and the controller use) and `9001` with
`protocol websockets` for anything that only speaks HTTP. The edge proxies
`mqtt.<domain>` to that second listener:

```js
// browser console, through your tunnel
const c = new Paho.MQTT.Client("mqtt.localhost", 8099, "/mqtt", "probe-" + Date.now());
c.connect({ onSuccess: () => c.subscribe("sensors/#") });
```

The broker only completes the WebSocket handshake for the `mqtt` subprotocol, which
Paho and the mosquitto clients send on their own. A raw client (or a hand-written
`curl` check) has to send `Sec-WebSocket-Protocol: mqtt`, otherwise the edge answers
`502` and the broker logs `bad socket read/write`.

```bash
# or with a CLI that supports ws, e.g. mosquitto_sub with websockets build
mosquitto_sub -h mqtt.localhost -p 8099 -t 'sensors/#' -V mqttv311 --ws
```

Inside the stack keep using `mosquitto:1883`: it is one less hop and it keeps
working when the edge is down.

## Add a route

Two files, by design:

1. `apps/edge/app.json` — the `hosts` map is what `GET /rapi/edge` and
   `bin/tbctl routes` report:

   ```json
   "hosts": {
     "docs": {"what": "scenario documentation", "probe": "/README.md"}
   }
   ```

2. `apps/edge/Caddyfile` — the site that actually routes it:

   ```
   http://docs.{$TB_EDGE_DOMAIN:localhost} {
       reverse_proxy {$TB_EDGE_DOCS_UP:docs:8080}
   }
   ```

`tests/test_edge.py` fails when the two disagree, so a host cannot be documented
without being routed (or routed without being reported).

Then apply it — the Caddyfile is bind-mounted, so no image is built:

```bash
bin/tbctl edge reload              # caddy reload, through the API; a second of downtime
bin/tbctl routes                   # the new host is there, with its status code
```

If the new upstream is a container of a *new* app, deploy that app first
(`bin/tbctl deploy <app>`); a route pointing at something that does not exist
answers `502`, which `routes` shows as the status code instead of `200`.

## Configuration

| var | default | meaning |
|---|---|---|
| `TB_EDGE_PORT` | 8099 | the one published port (host) → port 80 in the container |
| `TB_EDGE_DOMAIN` | `localhost` | suffix of every name (`api.<domain>`, ...) |
| `TB_EDGE_IMAGE` | `caddy:2-alpine` | pin a Caddy release |
| `TB_EDGE_API_UP` | `thermobench-runtime:8090` | runtime API upstream |
| `TB_EDGE_SIM_UP` | `simulator:8080` | simulator upstream |
| `TB_EDGE_HA_UP` | `homeassistant:8123` | Home Assistant upstream |
| `TB_EDGE_MQTT_UP` | `mosquitto:9001` | MQTT WebSocket upstream |

The upstreams are only needed if you renamed a container or run a service outside
the compose project; the defaults match the rest of the stack.

## Troubleshooting

| symptom | cause / fix |
|---|---|
| the bare port shows the route map | you did not send a `Host` header — use one of the names, not `localhost:<port>/` |
| `502 Bad Gateway` on `ha.<domain>` | the `homeassistant` app is not deployed (the edge is, its upstream is not): `bin/tbctl deploy homeassistant` |
| `502` on `api.<domain>` right after `restart-agent` | the agent was recreated and is no longer on the app network; `bin/tbctl up` re-attaches it |
| browser resolves nothing | `*.localhost` should work in Chrome/Edge/Firefox; otherwise add the hosts entries above |
| `routes` prints `-` for mqtt | expected: an HTTP probe cannot open the WebSocket. Use the ws client to check |
| MQTT ws connects but no messages | the `mqtt` app is not deployed, or you subscribed to a prefix nothing publishes (see [API.md](API.md)) |
