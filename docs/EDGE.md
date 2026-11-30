# One port: the edge app

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

The whole stack publishes **one** port. The `edge` app puts
[Caddy](https://caddyserver.com) on it and decides what each request is: by path on
plain `localhost`, by host name for the services that need their own root.

```
                    the only published port (TB_PORT, default 8090)
                                      |
  http://localhost:8090/              |           Caddy (container <project>-edge)
  http://localhost:8090/rapi/health   |
  http://localhost:8090/mqtt          |      +------+------+---------+---------+
  http://ha.localhost:8090/           |      |      |      |         |         |
  http://mqtt.localhost:8090/mqtt     v      v      v      v         v         v
                                     localhost  ha   mqtt   api      sim     (catch-all)
                                        |       |      |      |         |
                                        v       v      v      v         v
                                   /rapi  simulator  Home  mosquitto   runtime
                                   agent              Assistant 9001 ws  agent
```

| you ask for | you get |
|---|---|
| `http://localhost:8090/` and any other path | the dashboard and the simulator REST API |
| `http://localhost:8090/rapi/*` | the runtime API (Swagger at `/rapi/docs`) |
| `http://localhost:8090/mqtt` | the broker's WebSocket |
| `http://ha.localhost:8090/` | Home Assistant |
| `http://sim.localhost:8090/`, `http://api.localhost:8090/` | the same two as above, under their own names |

So a browser needs no hosts file for the everyday work, and `curl` needs no
`Host` header either: `http://localhost:8090/rapi/health` is the API,
`http://localhost:8090/api/status` the simulator.

Inside the stack nothing changes: containers keep talking to `simulator:8080`,
`mosquitto:1883` (plain TCP), `homeassistant:8123` and `thermobench-runtime:8090`
on the compose network. The edge is only the outside door, and no other container
publishes a port.

## Deploy it

```bash
bin/tbctl deploy edge          # it is part of the default set: bin/tbctl deploy
bin/tbctl routes               # the map, with a live probe per route
bin/tbctl edge reload          # apply an edited Caddyfile (no rebuild, no restart)
```

The edge is not optional: without it the runtime API has no address you could
reach, so the agent adds `edge` to every deploy and leaves it running on `down`.

`bin/tbctl routes` prints one line per route and asks Caddy for each of them, so a
broken upstream (an app that is not deployed, a container still starting) shows up
immediately:

```
edge: http://localhost:8090   (domain localhost, port 8090)
  @              -> everything on plain localhost: ... [200]
  api.localhost  -> runtime API (/rapi/*, Swagger UI at /rapi/docs)  [200]
  ha.localhost   -> Home Assistant (also its websocket API)         [200]
  mqtt.localhost -> MQTT over WebSocket (subprotocol mqtt, path /mqtt) [-]
  sim.localhost  -> simulator dashboard and REST API                 [200]
forward port 8090 to this host and open the addresses above
```

MQTT shows `-` because an HTTP probe cannot open a WebSocket; everything else
reports the status code you would see in the browser.

## Reach it from your machine

One forward, because there is one port:

```bash
ssh -N -L 8090:localhost:8090 user@<host>
```

Then open `http://localhost:8090/` for the dashboard, `/rapi/docs` for the runtime
API, `http://ha.localhost:8090/` for Home Assistant, `ws://localhost:8090/mqtt` for
the broker.

`*.localhost` resolves to `127.0.0.1` in Chrome, Edge and Firefox without a hosts
file entry. `curl` and other CLI clients on Linux and WSL do **not** resolve it —
they use the plain port, or send the name as a header:

```bash
curl -s http://localhost:8090/rapi/health
curl -s -H 'Host: ha.localhost' http://localhost:8090/manifest.json
```

If your browser is old or you use another domain, add the names once:

```
# Windows: C:\Windows\System32\drivers\etc\hosts   (as administrator)
# Linux/macOS: /etc/hosts
127.0.0.1 api.localhost sim.localhost ha.localhost mqtt.localhost
```

## Use your own domain

Set `TB_EDGE_DOMAIN` on the target (in `config/tb.env`) and restart the stack:

```bash
TB_EDGE_DOMAIN=house.lan        # -> ha.house.lan:8090, mqtt.house.lan:8090, ...
```

Point `*.house.lan` at the host in your DNS (or in the hosts file of the machine
that browses it). One label in front of the domain is all the routing needs; the
names are `ha`, `mqtt`, `sim`, `api` and `@` for plain names (see
`apps/edge/app.json`).

The edge serves plain HTTP on purpose: these requests come through a tunnel, and
another TLS terminator in front (Caddy, Traefik, a reverse proxy you already run)
works unchanged. If you terminate TLS in the edge itself, change the site
addresses in `apps/edge/Caddyfile` from `http://ha.{$TB_EDGE_DOMAIN}` to
`ha.{$TB_EDGE_DOMAIN}`, publish 443 as well, and drop `auto_https off`.

## MQTT over WebSocket

The broker listens twice: `1883` for the containers (plain MQTT, what the
simulator, the bridge and the controller use) and `9001` with
`protocol websockets` for anything that only speaks HTTP. The edge proxies
`/mqtt` (and `mqtt.<domain>`) to that second listener:

```js
// browser console, through your tunnel
const c = new Paho.MQTT.Client(location.hostname, 8090, "/mqtt", "probe-" + Date.now());
c.connect({ onSuccess: () => c.subscribe("sensors/#") });
```

The broker only completes the WebSocket handshake for the `mqtt` subprotocol, which
Paho and the mosquitto clients send on their own. A raw client (or a hand-written
`curl` check) has to send `Sec-WebSocket-Protocol: mqtt`, otherwise the edge answers
`502` and the broker logs `bad socket read/write`.

```bash
# a CLI that speaks websockets, e.g. mosquitto_sub -L
mosquitto_sub -L ws://localhost:8090/mqtt -t 'sensors/#' -v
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

   A service that can live under a path on plain `localhost` needs no site of its
   own: add a `handle /prefix*` block to the `localhost` site instead, the way
   `/rapi/*` and `/mqtt` are done.

`tests/test_edge.py` fails when the two disagree, so a host cannot be documented
without being routed (or routed without being reported). It also fails if any
container other than the edge publishes a port.

Then apply it — the Caddyfile is bind-mounted, so no image is built:

```bash
bin/tbctl edge reload              # caddy reload, through the API; a second of downtime
bin/tbctl routes                   # the new route is there, with its status code
```

If the new upstream is a container of a *new* app, deploy that app first
(`bin/tbctl deploy <app>`); a route pointing at something that does not exist
answers `502`, which `routes` shows as the status code instead of `200`.

## Configuration

| var | default | meaning |
|---|---|---|
| `TB_PORT` | 8090 | **the** published port (host) → port 80 in the container |
| `TB_EDGE_DOMAIN` | `localhost` | suffix of every named route (`ha.<domain>`, ...) |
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
| `404`/route map on an unknown name | use `localhost` or one of the names above, or send it as the `Host` header |
| `502` on everything | the app behind that route is not deployed: `bin/tbctl deploy simulator` (or `mqtt`, `homeassistant`) |
| `502` on `api.*` right after `restart-agent` | the agent was recreated and is no longer on the app network; `bin/tbctl up` re-attaches it |
| nothing answers on the port at all | the edge container is down — it is the only way in, so fix it on the host: `docker compose -p thermobench up -d edge` |
| browser resolves nothing | `*.localhost` should work in Chrome/Edge/Firefox; otherwise add the hosts entries above |
| `routes` prints `-` for mqtt | expected: an HTTP probe cannot open the WebSocket. Use the ws client to check |
| MQTT ws connects but no messages | the `mqtt` app is not deployed, or you subscribed to a prefix nothing publishes (see [API.md](API.md)) |
