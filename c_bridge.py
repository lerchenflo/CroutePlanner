"""Bridge to the C route finder: compile *.c with gcc, write input CSV, run the binary, read the route CSV."""
import glob
import os
import subprocess
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.path.join(ROOT, "build")
BINARY = os.path.join(BUILD_DIR, "croute")
RUN_DIR = os.path.join(ROOT, "data", "run")  # CSV files of the last run end up here
GCC = ["gcc", "-std=c11", "-Wall", "-Wextra", "-O2"]
TIMEOUT_S = 120


class BridgeError(Exception):
    pass


# ---------------------------------------------------------------------------
# CSV interface: TODO, format is designed by the project author.
# ---------------------------------------------------------------------------

def write_input(graph, start_id, end_id, run_dir):
    """Write the input CSV file(s) for the C program into run_dir.

    Returns the command line arguments for the C program (without the program name).

    Available data (see osm_data.Graph):
      graph.coords  dict  node id -> [lat, lon]
      graph.edges   list  (from_id, to_id, length_m, shape), directed
      start_id, end_id    node ids (OSM ids, up to ~1.3e10: need a 64-bit type in C)
    """
    raise BridgeError("CSV-Format noch nicht definiert: c_bridge.write_input() ausfüllen")


def read_route(run_dir):
    """Read the route the C program wrote into run_dir.

    Returns the route as a list of node ids from start to end (consecutive ids must be connected by an edge).
    """
    raise BridgeError("CSV-Format noch nicht definiert: c_bridge.read_route() ausfüllen")


# ---------------------------------------------------------------------------

def compile_if_needed(force=False):
    """Compile all *.c files in the project root when forced or one of them (or a *.h) is newer than the binary."""
    sources = sorted(glob.glob(os.path.join(ROOT, "*.c")))
    if not sources:
        raise BridgeError("Keine .c-Datei im Projektordner gefunden")
    newest = max(os.path.getmtime(p) for p in sources + glob.glob(os.path.join(ROOT, "*.h")))
    if not force and os.path.exists(BINARY) and os.path.getmtime(BINARY) >= newest:
        return {"compiled": False, "output": ""}
    os.makedirs(BUILD_DIR, exist_ok=True)
    cmd = GCC + ["-o", BINARY] + [os.path.basename(p) for p in sources] + ["-lm"]
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    info = {"compiled": True, "command": " ".join(cmd), "output": p.stdout + p.stderr}
    if p.returncode != 0:
        raise BridgeError("gcc fehlgeschlagen", info)
    return info


def run(graph, start_id, end_id, force_compile=False):
    """Compile, run the C program and return a dict for the web UI.

    Keys: gcc, args, returncode, stdout, stderr, seconds, and either route (list of node ids) or error.
    """
    result = {}
    try:
        result["gcc"] = compile_if_needed(force_compile)
        os.makedirs(RUN_DIR, exist_ok=True)
        args = [str(a) for a in write_input(graph, start_id, end_id, RUN_DIR)]
        result["args"] = args
        t0 = time.time()
        try:
            p = subprocess.run([BINARY] + args, cwd=RUN_DIR, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            # TimeoutExpired always carries bytes, even with text=True
            result.update(stdout=(e.stdout or b"").decode(errors="replace"),
                          stderr=(e.stderr or b"").decode(errors="replace"))
            raise BridgeError(f"C-Programm nach {TIMEOUT_S} s abgebrochen")
        result.update(seconds=round(time.time() - t0, 3), returncode=p.returncode,
                      stdout=p.stdout, stderr=p.stderr)
        if p.returncode != 0:
            raise BridgeError(f"C-Programm beendet mit Code {p.returncode}")
        result["route"] = read_route(RUN_DIR)
    except BridgeError as e:
        result["error"] = e.args[0]
        if len(e.args) > 1:
            result["gcc"] = e.args[1]
    return result
