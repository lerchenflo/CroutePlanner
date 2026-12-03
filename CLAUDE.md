# CroutePlanner

Student project for learning structured programming in C: a route finder (A*/Dijkstra) on OSM data.
Project docs (README) are in German.

## Rules
- All C code (`*.c`, `*.h`) is written by the user. Never write or change C code; only the Python/web wrapper.
- The CSV interface between wrapper and C program is designed by the user. Until it is defined,
  `c_bridge.write_input()` / `c_bridge.read_route()` stay stubs; do not invent a format.
- Graph node ids are real OSM node ids (up to ~1.3e10): a 64-bit type is needed in C.

## Run
`./croute.py [--port 8080] [--no-browser] [--url PBF_URL]`: one command. It creates `.venv` (pip osmium) on first start,
downloads the Vorarlberg extract (openstreetmap.fr, Geofabrik has no Vorarlberg file), caches extracted roads
and serves the map UI on 127.0.0.1.

## Files
- `croute.py`: entry point, venv bootstrap, HTTP server (`/`, `/api/info`, `POST /api/route`).
- `osm_data.py`: download, extraction with pyosmium (cache `data/<region>-roads.json`), `Graph` per mode
  (car/bike/foot, access + oneway rules), reduced to junctions/dead ends; edges keep road shape for drawing.
- `c_bridge.py`: gcc compile of all root `*.c` (only when changed, or forced via the "C neu starten" button),
  runs `build/croute` in `data/run/`, CSV stubs.
- `web/index.html`: Leaflet UI (German labels): click start/end, road type, route, gcc/stdout/stderr.

## Git-ignored
`.venv/`, `data/` (pbf, roads cache, run CSVs), `build/`, `__pycache__/`.
