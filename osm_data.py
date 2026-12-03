"""Download the OSM extract and turn it into a routable road graph.

Pipeline: .osm.pbf (download once) -> roads cache JSON (extract once) -> Graph per mode (in memory).
"""
import json
import math
import os
import time
import urllib.request
from collections import Counter

USER_AGENT = "CroutePlanner/0.1"
CACHE_VERSION = 1

# Tags kept from each highway way, everything else is dropped during extraction.
KEEP_TAGS = ("highway", "oneway", "oneway:bicycle", "junction", "access", "vehicle",
             "motor_vehicle", "motorcar", "bicycle", "foot", "area")

MODES = {"car": "Auto", "bike": "Fahrrad", "foot": "Zu Fuß"}

_MOTORWAY = {"motorway", "motorway_link", "trunk", "trunk_link"}
_ROADS = {"primary", "primary_link", "secondary", "secondary_link", "tertiary",
          "tertiary_link", "unclassified", "residential", "living_street", "service", "road"}

# highway values usable without any access tag
_DEFAULT = {
    "car": _MOTORWAY | _ROADS,
    "bike": _ROADS | {"cycleway", "path", "track"},
    "foot": _ROADS | {"footway", "pedestrian", "path", "track", "steps"},
}
# highway values usable only with an explicit permission (e.g. footway + bicycle=yes)
_OPTIONAL = {
    "car": set(),
    "bike": {"footway", "pedestrian", "bridleway"},
    "foot": {"cycleway", "bridleway"},
}
# access tags per mode, most specific first: the first tag present decides
_ACCESS_KEYS = {
    "car": ("motorcar", "motor_vehicle", "vehicle", "access"),
    "bike": ("bicycle", "vehicle", "access"),
    "foot": ("foot", "access"),
}
_DENIED = {"no", "private", "agricultural", "forestry"}


def download(url, dest):
    """Download url to dest (skipped if dest exists). Shows progress in the terminal."""
    if os.path.exists(dest):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    print(f"Downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done * 100 / total:5.1f}%  {done >> 20}/{total >> 20} MB", end="", flush=True)
    print()
    os.replace(tmp, dest)
    return dest


def load_roads(pbf, cache):
    """Return all highway ways + their node coordinates, extracting from the .pbf on first use."""
    if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(pbf):
        with open(cache, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") == CACHE_VERSION:
            data["nodes"] = {int(k): v for k, v in data["nodes"].items()}
            return data
    data = _extract(pbf)
    tmp = cache + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, cache)
    return data


def _extract(pbf):
    import osmium  # only needed here, installed into .venv by croute.py

    class Handler(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.nodes = {}
            self.ways = []

        def way(self, w):
            if "highway" not in w.tags or w.tags.get("area") == "yes":
                return
            refs = []
            for n in w.nodes:
                if not n.location.valid():
                    continue
                refs.append(n.ref)
                if n.ref not in self.nodes:
                    self.nodes[n.ref] = [round(n.lat, 7), round(n.lon, 7)]
            if len(refs) < 2:
                return
            tags = {k: w.tags.get(k) for k in KEEP_TAGS if k in w.tags}
            self.ways.append({"id": w.id, "tags": tags, "nodes": refs})

    print(f"Extracting roads from {os.path.basename(pbf)} (first start only) ...")
    t0 = time.time()
    h = Handler()
    h.apply_file(pbf, locations=True)
    lats = [p[0] for p in h.nodes.values()]
    lons = [p[1] for p in h.nodes.values()]
    print(f"  {len(h.ways)} ways, {len(h.nodes)} nodes in {time.time() - t0:.0f} s")
    return {
        "version": CACHE_VERSION,
        "bounds": [[min(lats), min(lons)], [max(lats), max(lons)]],
        "nodes": h.nodes,
        "ways": h.ways,
    }


def _allowed(tags, mode):
    explicit = None
    for key in _ACCESS_KEYS[mode]:
        if key in tags:
            explicit = tags[key] not in _DENIED
            break
    if explicit is False:
        return False
    if tags["highway"] in _DEFAULT[mode]:
        return True
    return explicit is True and tags["highway"] in _OPTIONAL[mode]


def _direction(tags, mode):
    """1 = only along the way, -1 = only against it, 0 = both directions."""
    if mode == "foot" or (mode == "bike" and tags.get("oneway:bicycle") == "no"):
        return 0
    oneway = tags.get("oneway")
    if oneway in ("yes", "true", "1"):
        return 1
    if oneway in ("-1", "reverse"):
        return -1
    if oneway == "no":
        return 0
    if tags["highway"] in ("motorway", "motorway_link") or tags.get("junction") in ("roundabout", "circular"):
        return 1
    return 0


def _dist(a, b):
    """Haversine distance in metres between two [lat, lon] points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(h))


class Graph:
    """Road graph for one mode, reduced to junctions and dead ends ("only roads with connections").

    coords: graph node id (OSM node id) -> [lat, lon]
    edges:  directed (from_id, to_id, length_m, shape); shape = OSM node ids along the road, both ends included.
            Two-way roads appear twice, once per direction.
    """

    def __init__(self, roads, mode):
        t0 = time.time()
        self.mode = mode
        self._pts = roads["nodes"]
        ways = [w for w in roads["ways"] if _allowed(w["tags"], mode)]

        # a node becomes a graph node if it is a way end or used more than once (junction)
        uses = Counter()
        for w in ways:
            uses.update(w["nodes"])
            uses[w["nodes"][0]] += 1
            uses[w["nodes"][-1]] += 1

        self.edges = []
        for w in ways:
            d = _direction(w["tags"], mode)
            refs = w["nodes"]
            start, length = 0, 0.0
            for i in range(1, len(refs)):
                length += _dist(self._pts[refs[i - 1]], self._pts[refs[i]])
                if uses[refs[i]] < 2:
                    continue
                a, b, shape = refs[start], refs[i], refs[start:i + 1]
                if a != b:
                    if d >= 0:
                        self.edges.append((a, b, length, shape))
                    if d <= 0:
                        self.edges.append((b, a, length, shape[::-1]))
                start, length = i, 0.0

        self.coords = {}
        self._best = {}  # (from, to) -> index of the shortest edge between them
        for idx, (a, b, length, _) in enumerate(self.edges):
            self.coords[a] = self._pts[a]
            self.coords[b] = self._pts[b]
            cur = self._best.get((a, b))
            if cur is None or length < self.edges[cur][2]:
                self._best[(a, b)] = idx
        self._snap = self._largest_component()
        print(f"Graph '{mode}': {len(self.coords)} nodes, {len(self.edges)} edges ({time.time() - t0:.1f} s)")

    def _largest_component(self):
        """Nodes of the biggest connected part, so clicks never snap to an isolated road piece."""
        parent = {n: n for n in self.coords}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for a, b, _, _ in self.edges:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
        if not parent:
            return []
        root = Counter(find(n) for n in parent).most_common(1)[0][0]
        return [(n, *self.coords[n]) for n in parent if find(n) == root]

    def nearest(self, lat, lon):
        """Graph node id closest to the given point."""
        if not self._snap:
            raise ValueError(f"Graph '{self.mode}' ist leer")
        k = math.cos(math.radians(lat))
        return min(self._snap, key=lambda t: (t[1] - lat) ** 2 + ((t[2] - lon) * k) ** 2)[0]

    def route_shape(self, ids):
        """Coordinates and length (m) of a route given as graph node ids.

        Raises ValueError if the route is empty or uses a connection that is not an edge.
        """
        if not ids:
            raise ValueError("Route ist leer")
        if ids[0] not in self.coords:
            raise ValueError(f"Knoten {ids[0]} ist nicht im Graph")
        coords, length = [self.coords[ids[0]]], 0.0
        for a, b in zip(ids, ids[1:]):
            idx = self._best.get((a, b))
            if idx is None:
                raise ValueError(f"Keine Kante {a} -> {b} im Graph")
            _, _, edge_len, shape = self.edges[idx]
            length += edge_len
            coords.extend(self._pts[n] for n in shape[1:])
        return coords, length
