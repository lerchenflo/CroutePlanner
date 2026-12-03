#!/usr/bin/env python3
"""CroutePlanner: download the OSM map, extract the roads, show a map in the browser and run the C route finder.

Usage: ./croute.py [--port 8080] [--no-browser] [--url PBF_URL]
First start creates .venv (pip install osmium), downloads and extracts the map; later starts use the cache in data/.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(ROOT, ".venv")
DEFAULT_URL = "https://download.openstreetmap.fr/extracts/europe/austria/vorarlberg-latest.osm.pbf"


def ensure_venv():
    """Re-run this script inside .venv, creating it and installing osmium if needed."""
    if os.path.realpath(sys.prefix) == os.path.realpath(VENV):
        return
    py = os.path.join(VENV, "bin", "python")
    if not os.path.exists(py):
        print("Creating .venv (first start only) ...")
        import venv
        venv.create(VENV, with_pip=True)
    if subprocess.run([py, "-c", "import osmium"], capture_output=True).returncode != 0:
        print("Installing osmium into .venv ...")
        subprocess.run([py, "-m", "pip", "install", "--quiet", "osmium"], check=True)
    os.execv(py, [py, os.path.abspath(__file__), *sys.argv[1:]])


def main():
    ensure_venv()
    sys.stdout.reconfigure(line_buffering=True)  # progress shows up even when output is piped

    import argparse
    import json
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import c_bridge
    import osm_data

    ap = argparse.ArgumentParser(description="CroutePlanner")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--url", default=DEFAULT_URL, help="URL of the .osm.pbf extract")
    opts = ap.parse_args()

    data_dir = os.path.join(ROOT, "data")
    pbf_name = os.path.basename(opts.url)
    region = pbf_name.split("-latest")[0].split(".osm")[0]
    pbf = osm_data.download(opts.url, os.path.join(data_dir, pbf_name))
    roads = osm_data.load_roads(pbf, os.path.join(data_dir, f"{region}-roads.json"))

    graphs = {}
    lock = threading.Lock()  # one route request at a time (shared run dir, graph cache)

    def get_graph(mode):
        if mode not in graphs:
            graphs[mode] = osm_data.Graph(roads, mode)
        return graphs[mode]

    def route(req):
        mode = req.get("mode")
        if mode not in osm_data.MODES:
            return {"error": f"Unbekannter Modus: {mode}"}
        try:
            (slat, slon), (elat, elon) = [(float(p[0]), float(p[1])) for p in (req["start"], req["end"])]
        except (KeyError, TypeError, ValueError, IndexError):
            return {"error": "start/end fehlen oder ungültig"}
        with lock:
            graph = get_graph(mode)
            s, e = graph.nearest(slat, slon), graph.nearest(elat, elon)
            res = {
                "graph": {"nodes": len(graph.coords), "edges": len(graph.edges)},
                "start": {"id": s, "pos": graph.coords[s]},
                "end": {"id": e, "pos": graph.coords[e]},
            }
            res["c"] = c_bridge.run(graph, s, e, force_compile=bool(req.get("recompile")))
            ids = res["c"].pop("route", None)
            if "error" in res["c"]:
                res["error"] = res["c"]["error"]
            elif ids is not None:
                try:
                    coords, length = graph.route_shape(ids)
                    res["route"] = {"coords": coords, "length_m": round(length), "nodes": len(ids)}
                except ValueError as ex:
                    res["error"] = f"Ungültige Route vom C-Programm: {ex}"
        return res

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(os.path.join(ROOT, "web", "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif self.path == "/api/info":
                self._send(200, {"region": region, "bounds": roads["bounds"], "modes": osm_data.MODES})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/api/route":
                return self._send(404, {"error": "not found"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            except ValueError:
                return self._send(400, {"error": "ungültiges JSON"})
            try:
                self._send(200, route(req))
            except Exception as ex:  # show unexpected errors in the UI instead of a dead request
                self._send(500, {"error": f"{type(ex).__name__}: {ex}"})

        def log_message(self, fmt, *args):
            pass  # keep the terminal for download/graph/gcc messages

    server = ThreadingHTTPServer(("127.0.0.1", opts.port), Handler)
    url = f"http://localhost:{opts.port}/"
    print(f"CroutePlanner running at {url}  (Ctrl+C to stop)")
    if not opts.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
