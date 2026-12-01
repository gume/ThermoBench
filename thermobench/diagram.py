"""Scenario diagram: automatic layout of the component graph as an SVG schematic.

Layout rules (matching how the scenario is wired):

  - the boiler sits at the top, with a supply manifold below it and a return
    manifold under that,
  - every hydraulic circuit (emitters grouped by their ``circuit`` param) is a
    vertical column: forward (supply) line on the left, return line on the right,
  - on the forward line sit the circuit's pump and then its three-way mixer
    (if present); the mixer's cold port taps the return line,
  - emitters hang between the lines (radiator / floor symbols), each with its
    room box on the right side of the column,
  - AC units are drawn inside their room's column, linked to the room with a
    dashed "air heat" line,
  - live sensor values are written on the units.

Only the components that take part in the heating topology are drawn; other
component types are ignored.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

# ---- geometry -----------------------------------------------------------------
M = 30                    # outer margin
COL_W = 320               # column width
BOILER_W, BOILER_H = 170, 64
BOILER_Y = 26
BUS_SUPPLY_Y = 104        # supply manifold
BUS_RETURN_Y = 112        # return manifold
FX_OFF = 30               # forward line offset inside a column
EMIT_OFF, EMIT_W, EMIT_H = 52, 96, 46
RX_OFF = 176              # return line offset inside a column
ROOM_OFF, ROOM_W = 196, 106
PUMP_Y, MIXER_Y = 140, 210
ROWS_Y0 = 268
ROW_H = 74
AC_H, AC_GAP = 34, 8      # an air unit sits inside its room box, under the emitter
LEGEND_H = 74

COLORS = {"supply": "#d2793a", "return": "#3d7ab8", "cold": "#3d7ab8", "air": "#e8a33d"}
MUTED = "#8494a3"
TEXT = "#d7dee6"

EMITTER_TYPES = ("radiator", "floor")


# ---- small helpers ------------------------------------------------------------
def _f(value: Any, nd: int = 1, suffix: str = "") -> str:
    try:
        return f"{float(value):.{nd}f}{suffix}"
    except (TypeError, ValueError):
        return str(value)


def _time_str(seconds: Any) -> str:
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return "--:--:--"
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _text(x: float, y: float, text: str, size: float = 11, anchor: str = "middle",
          fill: str = TEXT, weight: str = "normal", cls: str = "diag-text") -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
            f'fill="{fill}" font-weight="{weight}" class="{cls}">{escape(str(text))}</text>')


# ---- layout ---------------------------------------------------------------------
def build_diagram(snapshot: dict) -> dict:
    """Build the diagram layout (nodes, pipes, labels, columns) from an engine snapshot."""
    comps = snapshot.get("components", {})
    conns = snapshot.get("connections", [])
    status = snapshot.get("status", {})
    scenario = snapshot.get("scenario", {})
    weather = scenario.get("weather", {}) or {}

    def kind(cid: str) -> str:
        return comps[cid]["type"]

    def feeders(cid: str, port: str) -> List[str]:
        return [c["from"].split(".")[0] for c in conns if c["to"] == f"{cid}.{port}"]

    def targets(cid: str, port: str) -> List[str]:
        return [c["to"].split(".")[0] for c in conns if c["from"] == f"{cid}.{port}"]

    boilers = [c for c in comps if kind(c) == "boiler"]
    emitters = [c for c in comps if kind(c) in EMITTER_TYPES]
    acs = [c for c in comps if kind(c) == "ac"]

    def room_of(cid: str) -> Optional[str]:
        for dst in targets(cid, "heat_kw"):
            if kind(dst) == "room":
                return dst
        for src in feeders(cid, "room_temp"):
            if kind(src) == "room":
                return src
        return None

    circuits: Dict[str, List[str]] = {}
    for cid in emitters:
        name = str(comps[cid]["params"].get("circuit", "main"))
        circuits.setdefault(name, []).append(cid)

    acs_by_room: Dict[str, List[str]] = {}
    for cid in acs:
        room = room_of(cid)
        if room:
            acs_by_room.setdefault(room, []).append(cid)

    def circuit_feed(ids: List[str]):
        pump = next((s for cid in ids for s in feeders(cid, "flow") if kind(s) == "pump"), None)
        mixer = next((s for cid in ids for s in feeders(cid, "supply_temp")
                      if kind(s) == "mixer"), None)
        return pump, mixer

    def node(cid: str, role: str, x: float, y: float, w: float, h: float,
             column: Optional[str] = None) -> dict:
        c = comps[cid]
        return {"id": cid, "type": c["type"], "role": role,
                "x": x, "y": y, "w": w, "h": h, "label": cid, "column": column,
                "values": dict(c.get("sensors", {})),
                "controls": dict(c.get("controls", {})),
                "params": dict(c.get("params", {}))}

    n_cols = max(1, len(circuits))
    width = M * 2 + n_cols * COL_W
    bcx = width / 2.0
    boiler = boilers[0] if boilers else None

    nodes: List[dict] = []
    pipes: List[dict] = []
    labels: List[dict] = []
    columns: List[dict] = []

    # manifold buses
    pipes.append({"points": [(M, BUS_SUPPLY_Y), (width - M, BUS_SUPPLY_Y)],
                  "kind": "supply", "width": 3.5})
    pipes.append({"points": [(M, BUS_RETURN_Y), (width - M, BUS_RETURN_Y)],
                  "kind": "return", "width": 3.5})

    if boiler:
        bx = (width - BOILER_W) / 2.0
        nodes.append(node(boiler, "boiler", bx, BOILER_Y, BOILER_W, BOILER_H))
        stub_top = BOILER_Y + BOILER_H
        pipes.append({"points": [(bcx - 46, stub_top), (bcx - 46, BUS_SUPPLY_Y)],
                      "kind": "supply", "width": 3.5})
        pipes.append({"points": [(bcx + 46, stub_top), (bcx + 46, BUS_RETURN_Y)],
                      "kind": "return", "width": 3.5})

    max_bottom = ROWS_Y0 + EMIT_H

    for i, (circuit_name, ids) in enumerate(circuits.items()):
        x0 = M + i * COL_W
        fx = x0 + FX_OFF
        rx = x0 + RX_OFF
        emit_x = x0 + EMIT_OFF
        room_x = x0 + ROOM_OFF
        pump, mixer = circuit_feed(ids)
        # forward-line order: pump then mixer, unless the mixer is plumbed before the pump
        mixer_first = bool(mixer and comps[mixer]["params"].get("before_pump"))
        pump_y, mixer_y = (MIXER_Y, PUMP_Y) if mixer_first else (PUMP_Y, MIXER_Y)
        col_bottom = ROWS_Y0 + EMIT_H

        labels.append({"x": x0 + 8, "y": BUS_SUPPLY_Y - 8, "text": f"{circuit_name.upper()} CIRCUIT",
                       "size": 10, "anchor": "start", "fill": MUTED, "cls": "diag-muted"})

        rows = [{"id": cid, "y": ROWS_Y0 + j * ROW_H} for j, cid in enumerate(ids)]

        def room_groups():
            """(first, last, room, air_units) for every room in this column."""
            out = []
            k = 0
            while k < len(rows):
                room = room_of(rows[k]["id"])
                if room is None:
                    k += 1
                    continue
                m = k
                while m + 1 < len(rows) and room_of(rows[m + 1]["id"]) == room:
                    m += 1
                out.append((k, m, room, acs_by_room.get(room, [])))
                k = m + 1
            return out

        groups = room_groups()
        # a room with air units grows downwards: push the following rows down so
        # nothing is drawn over anything else
        for first, last, _room, acs in groups:
            extra = len(acs) * (AC_H + AC_GAP)
            if extra:
                for later in rows[last + 1:]:
                    later["y"] += extra
        last_cy = rows[-1]["y"] + EMIT_H / 2.0 if rows else ROWS_Y0

        # main lines (pump/mixer circles are drawn on top of the supply line)
        pipes.append({"points": [(fx, BUS_SUPPLY_Y), (fx, last_cy)],
                      "kind": "supply", "width": 3.5})
        pipes.append({"points": [(rx, last_cy), (rx, BUS_RETURN_Y)],
                      "kind": "return", "width": 3.5})

        if pump:
            nodes.append(node(pump, "pump", fx - 15, pump_y - 15, 30, 30, circuit_name))
        if mixer:
            nodes.append(node(mixer, "mixer", fx - 15, mixer_y - 15, 30, 30, circuit_name))
            # three-way: cold port taps the return line
            pipes.append({"points": [(rx, mixer_y), (fx + 15, mixer_y)],
                          "kind": "cold", "width": 2})

        for row in rows:
            cy = row["y"] + EMIT_H / 2.0
            pipes.append({"points": [(fx, cy), (emit_x, cy)], "kind": "supply", "width": 2})
            pipes.append({"points": [(emit_x + EMIT_W, cy), (rx, cy)], "kind": "return", "width": 2})
            nodes.append(node(row["id"], "emitter", emit_x, row["y"], EMIT_W, EMIT_H, circuit_name))

        # room boxes: merge consecutive emitters that feed the same room; an air unit
        # (AC) is part of the room box, below the emitter it shares the room with
        for first, last, room, acs in groups:
            top = rows[first]["y"] - 6
            natural_bottom = rows[last]["y"] + EMIT_H + 6
            bottom = natural_bottom + len(acs) * (AC_H + AC_GAP)
            nodes.append(node(room, "room", room_x, top, ROOM_W, bottom - top, circuit_name))
            ac_y = natural_bottom
            for ac in acs:
                ac_y += AC_GAP
                nodes.append(node(ac, "ac", room_x + 6, ac_y, ROOM_W - 12, AC_H, circuit_name))
                pipes.append({"points": [(room_x + ROOM_W / 2.0, natural_bottom),
                                        (room_x + ROOM_W / 2.0, ac_y)],
                              "kind": "air", "width": 2})
                ac_y += AC_H
            col_bottom = max(col_bottom, bottom)

        col_bottom = max(col_bottom, rows[-1]["y"] + EMIT_H if rows else ROWS_Y0 + EMIT_H)
        max_bottom = max(max_bottom, col_bottom)
        columns.append({"circuit": circuit_name, "x": x0, "fx": fx, "rx": rx,
                        "emitters": ids, "pump": pump, "mixer": mixer})

    height = max_bottom + LEGEND_H
    sim_time = _time_str(status.get("sim_time"))
    outdoor = weather.get("outdoor_temp")
    labels.append({"x": M, "y": 18, "text": str(scenario.get("name", "scenario")),
                   "size": 14, "anchor": "start", "fill": TEXT, "cls": "diag-title"})
    meta = f"sim {sim_time}"
    if outdoor is not None:
        meta = f"outdoor {_f(outdoor, 1, ' °C')}  ·  {meta}"
    labels.append({"x": width - M, "y": 18, "text": meta, "size": 10,
                   "anchor": "end", "fill": MUTED, "cls": "diag-muted"})

    legend_y = height - 26
    # swatch first, label underneath it: the line must not run through the text
    pipes.append({"points": [(M, legend_y), (M + 40, legend_y)], "kind": "supply", "width": 3})
    pipes.append({"points": [(M + 170, legend_y), (M + 200, legend_y)], "kind": "return",
                  "width": 3})
    pipes.append({"points": [(M + 300, legend_y), (M + 330, legend_y)], "kind": "cold",
                  "width": 2})
    pipes.append({"points": [(M + 300, legend_y + 6), (M + 330, legend_y + 6)], "kind": "air",
                  "width": 2})
    labels.append({"x": M, "y": legend_y + 20, "text": "forward (supply)", "size": 10,
                   "anchor": "start", "fill": MUTED, "cls": "diag-muted"})
    labels.append({"x": M + 170, "y": legend_y + 20, "text": "return", "size": 10,
                   "anchor": "start", "fill": MUTED, "cls": "diag-muted"})
    labels.append({"x": M + 300, "y": legend_y + 20, "text": "mixer cold / air heat", "size": 10,
                   "anchor": "start", "fill": MUTED, "cls": "diag-muted"})

    return {"scenario": scenario.get("name", "scenario"), "width": width, "height": height,
            "columns": columns, "nodes": nodes, "pipes": pipes, "labels": labels}


# ---- SVG rendering ---------------------------------------------------------------
def render_svg(diagram: dict) -> str:
    w = diagram["width"]
    h = diagram["height"]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
           f'width="{w:.0f}" height="{h:.0f}" '
           f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" role="img" '
           f'aria-label="scenario diagram">']
    out.append(f'<rect x="0" y="0" width="{w:.0f}" height="{h:.0f}" fill="transparent"/>')

    for p in diagram["pipes"]:
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in p["points"])
        dash = ""
        if p["kind"] == "air":
            dash = ' stroke-dasharray="6 5"'
        elif p["kind"] == "cold":
            dash = ' stroke-dasharray="4 4"'
        out.append(f'<polyline points="{pts}" fill="none" stroke="{COLORS[p["kind"]]}" '
                   f'stroke-width="{p.get("width", 3)}" stroke-linecap="round" '
                   f'stroke-linejoin="round" class="diag-{p["kind"]}"{dash}/>')

    for n in diagram["nodes"]:
        out.append(_node_svg(n))

    for l in diagram["labels"]:
        out.append(_text(l["x"], l["y"], l["text"], l.get("size", 11),
                         l.get("anchor", "start"), l.get("fill", MUTED),
                         cls=l.get("cls", "diag-muted")))
    out.append("</svg>")
    return "\n".join(out)


def _node_svg(n: dict) -> str:
    role = n["role"]
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    cx = x + w / 2.0
    v = n["values"]
    title = f"{n['id']} ({n['type']})"
    body: List[str] = []

    if role == "boiler":
        burner = bool(v.get("burner_on"))
        # the master switch is not the burner: a boiler that is on with its burner off is
        # the normal state between two firing cycles
        on = n["controls"].get("on", True)
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{h}" rx="12" '
                    f'fill="#232b36" stroke="#5b6d80" stroke-width="1.5" class="diag-box"/>')
        body.append(_text(cx, y + 18, "BOILER" if on else "BOILER · off", 10, fill=MUTED))
        body.append(_text(cx, y + 43, _f(v.get("supply_temp"), 1, " °C"), 18, weight="600",
                          fill=TEXT if on else MUTED))
        body.append(f'<circle cx="{x + w - 16:.1f}" cy="{y + 16:.1f}" r="5" '
                    f'fill="{"#e8a33d" if burner else "#4a5563"}" class="diag-burner"/>')
        body.append(_text(x + w - 16, y + 32, "burner", 8, fill=MUTED))

    elif role == "pump":
        body.append(f'<circle cx="{cx:.1f}" cy="{y + h / 2:.1f}" r="15" fill="#232b36" '
                    f'stroke="#5b6d80" stroke-width="1.5" class="diag-box"/>')
        body.append(f'<path d="M {cx - 4:.1f} {y + h / 2 - 6:.1f} L {cx + 7:.1f} {y + h / 2:.1f} '
                    f'L {cx - 4:.1f} {y + h / 2 + 6:.1f} Z" fill="#8fb3d9" class="diag-icon"/>')
        # label to the right of the symbol, inside the forward/return corridor, so it never
        # sits on the forward pipe
        body.append(_text(cx + 19, y + h / 2 + 1,
                          f"{n['id']}  {_f(v.get('flow'), 1, ' L/min')}", 9, anchor="start",
                          fill=MUTED))
        # the two pipe thermometers: forward over return, the drop between them
        if v.get("flow_temp") is not None:
            body.append(_text(cx + 19, y + h / 2 + 13,
                              f"fwd {_f(v.get('flow_temp'), 1)} / ret "
                              f"{_f(v.get('return_temp'), 1)} °C", 8, anchor="start",
                              fill="#5f6d7c"))

    elif role == "mixer":
        pos = n["params"].get("initial_position", 0.5)
        try:
            pos = float(v.get("position", pos))
        except (TypeError, ValueError):
            pos = 0.5
        pos = max(0.0, min(1.0, pos))
        body.append(f'<circle cx="{cx:.1f}" cy="{y + h / 2:.1f}" r="15" fill="#232b36" '
                    f'stroke="#5b6d80" stroke-width="1.5" class="diag-box"/>')
        body.append(_text(cx, y + h / 2 + 4, "M", 11, weight="600"))
        # value label beside the symbol, inside the forward/return corridor: the supply pipe
        # runs through cx and the cold port line at mixing height, so anything centred or
        # straddling those would hide the connections
        lx = cx + 19
        body.append(_text(lx, y + h / 2 - 5,
                          f"{pos * 100:.0f}%  {_f(v.get('supply_temp'), 1, '°C')}", 9,
                          anchor="start", fill=MUTED))
        gy = y + h / 2 + 9
        body.append(f'<rect x="{lx:.1f}" y="{gy:.1f}" width="44" height="4" rx="2" '
                    f'fill="#3a4552" class="diag-gauge"/>')
        body.append(f'<rect x="{lx:.1f}" y="{gy:.1f}" width="{44 * pos:.1f}" height="4" '
                    f'rx="2" fill="#d2793a" class="diag-gauge-fill"/>')

    elif role == "emitter":
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{h}" rx="6" '
                    f'fill="#232b36" stroke="#5b6d80" stroke-width="1.2" class="diag-box"/>')
        if n["type"] == "radiator":
            for k in range(1, 6):
                fx_ = x + 8 + k * (w - 16) / 6.0
                body.append(f'<line x1="{fx_:.1f}" y1="{y + 10:.1f}" x2="{fx_:.1f}" '
                            f'y2="{y + h - 10:.1f}" stroke="#4a5b6d" stroke-width="1.5" '
                            f'class="diag-icon"/>')
        else:  # floor heating: serpentine pipe
            path = [f"M {x + 8:.1f} {y + 12:.1f}"]
            step = (w - 16) / 4.0
            yy = y + 12
            for k in range(4):
                path.append(f"L {x + 8 + step * (k + 1):.1f} {yy:.1f}")
                yy = y + h - 12 if yy == y + 12 else y + 12
                path.append(f"L {x + 8 + step * (k + 1):.1f} {yy:.1f}")
            body.append(f'<path d="{" ".join(path)}" fill="none" stroke="#4a5b6d" '
                        f'stroke-width="1.5" class="diag-icon"/>')
        body.append(_text(cx, y + 15, n["id"], 10, fill=TEXT))
        body.append(_text(cx, y + 34, _f(v.get("heat_kw"), 2, " kW"), 12, weight="600"))

    elif role == "room":
        sp = n["controls"].get("setpoint")
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{h}" rx="10" '
                    f'fill="#1e2530" stroke="#3a4552" stroke-width="1.2" class="diag-box"/>')
        body.append(_text(cx, y + 17, n["id"], 10, fill=MUTED))
        body.append(_text(cx, y + 40, _f(v.get("temperature"), 1, " °C"), 17, weight="600"))
        if sp is not None:
            body.append(_text(cx, y + 56, f"set {_f(sp, 1, ' °C')}", 9, fill=MUTED))

    elif role == "ac":
        running = bool(v.get("running"))
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{h}" rx="6" '
                    f'fill="#232b36" stroke="#5b6d80" stroke-width="1.2" class="diag-box"/>')
        body.append(_text(x + 8, y + 14, n["id"], 9, anchor="start", fill=MUTED))
        body.append(_text(x + 8, y + 30, _f(v.get("heat_kw"), 2, " kW"), 11, anchor="start",
                          weight="600"))
        body.append(f'<circle cx="{x + w - 10:.1f}" cy="{y + 10:.1f}" r="4" '
                    f'fill="{"#4caf7d" if running else "#4a5563"}" class="diag-burner"/>')

    else:  # generic
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{h}" rx="6" '
                    f'fill="#232b36" stroke="#5b6d80" class="diag-box"/>')
        body.append(_text(cx, y + h / 2, n["id"], 10))

    return f'<g class="diag-node diag-{role}"><title>{escape(title)}</title>{"".join(body)}</g>'
