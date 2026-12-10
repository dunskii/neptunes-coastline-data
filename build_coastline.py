#!/usr/bin/env python3
"""Builds a coastline file (.nfcl), the coastline a location's coast facing is worked out from.

build_squares.py uses this module to cut the world into the squares the app downloads (#140);
run on its own it writes one file for a region, as it did for the Australian file the app
shipped before that.

Source:
  - OpenStreetMap coastline as lines, from osmdata.openstreetmap.de (coastlines-split-4326,
    built by OSMCoastline from natural=coastline). (c) OpenStreetMap contributors, ODbL 1.0.
    The file this writes is a Derivative Database under the ODbL.

What it does: reads the shapefile, joins the source's short pieces back into long lines,
simplifies them (Douglas-Peucker, in metres), rounds to 1e-5 degrees, cuts the lines at tile
edges and writes each tile deflated. The format is in README.md in this directory, and is read by
CoastlineIndex.kt. coast_facing.py is a port of the app's coastFacing(), used to check the result
at known beaches. Standard library only.

Usage:
  python tools/coastline-data/build_coastline.py                        # the committed asset (the defaults)
  python tools/coastline-data/build_coastline.py --measure              # size against accuracy, writes no asset
  python tools/coastline-data/build_coastline.py --region world --tolerance 10 --tile-degrees 1 --output world.nfcl
  python tools/coastline-data/build_coastline.py spot -33.8915,151.2767 # the full-detail facing at a point
  python tools/coastline-data/build_coastline.py decode FILE --bbox S,W,N,E --geojson out.json

The 927 MB source is downloaded once into .cache/ (git ignores it). --refresh downloads it again;
--offline never downloads.
"""

import argparse
import array
import datetime
import email.utils
import hashlib
import json
import math
import mmap
import os
import shutil
import struct
import sys
import time
import urllib.request
import zipfile
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import coast_facing as cf  # noqa: E402  (this directory, also for the worker processes)

SOURCE_NAME = "coastlines-split-4326.zip"
SOURCE_HOST = "https://osmdata.openstreetmap.de/"
SOURCE_URL = SOURCE_HOST + "download/" + SOURCE_NAME
MAX_SHAPEFILE_BYTES = 8 << 30   # lines.shp is 1.3 GB (2026-11); far more is not the coastline
SOURCE_MEMBER = "lines.shp"
USER_AGENT = "coastline-data-builder"

CACHE = HERE / ".cache"
ROOT = HERE.parent.parent
# Inside the app's repo the manifest and the test captures have their own places; in the public
# copy of this tool (the app's repo is private) they sit beside the scripts
_APP_ASSETS = ROOT / "app" / "src" / "main" / "assets"
_APP_FIXTURES = ROOT / "app" / "src" / "test" / "resources" / "coastline"
# One region's file is no longer an app asset (#140: the app downloads squares), so it stays out
# of the app's tree
OUTPUT = CACHE / "coastline.nfcl"
FIXTURES = _APP_FIXTURES if _APP_FIXTURES.is_dir() else HERE / "fixtures"

MAGIC = b"NFCL"
FORMAT_VERSION = 1
SCALES = (100_000, 1_000_000)   # units per degree the format allows
TILES_PER_DEGREE = (1, 2, 4)
MAX_COVERAGE_BOXES = 255

SOURCE_SCALE = 10_000_000       # OSM stores coordinates to 1e-7 degrees
# OSMCoastline writes its lines with the land on the RIGHT, the reverse of OSM's own ways (found
# 2026-11-22: every beach faced 180 degrees off). Each line is turned round as it is read, so the
# asset has land on the left, as coastFacing() expects. check_orientation() fails if this is wrong.
SOURCE_LAND_ON_RIGHT = True
REACH_METRES = 1_500.0          # CoastlineIndex.COASTLINE_REACH_METRES: what a lookup hands coastFacing()
MAX_CHAIN_POINTS = 100_000      # joined source pieces are simplified in lines of at most this many points
BATCH_POINTS = 150_000          # points a worker process takes at a time

# Coverage presets: (south, west, north, east) in whole degrees, so they sit on tile edges
REGIONS = {
    "world": [(-90, -180, 90, 180)],
    "australia": [
        (-45, 112, -9, 155),   # the mainland, Tasmania, the Torres Strait and the Great Barrier Reef
        (-32, 159, -31, 160),  # Lord Howe Island
        (-30, 167, -28, 168),  # Norfolk Island
        (-11, 105, -10, 106),  # Christmas Island
        (-13, 96, -11, 97),    # Cocos (Keeling) Islands
    ],
}

# Fewer points than this means a broken download or a wrong region, not a coastline
# (2026-11-22: at 40 m the world has 7.6 million and Australia 290,000)
MIN_POINTS = {"world": 3_000_000, "australia": 150_000}

# The nine places of app/src/test/resources/coastline/ (Overpass captures of 2026-11-21). The
# facing is what coastFacing() gives on the capture; None is UNKNOWN. Pittwater is 256.2 with ways
# joined, as the app does; the fixtures' README says 255.3, which is the figure without joining.
BEACHES = [
    ("Bondi", "bondi_beach", -33.8915, 151.2767, 149.6),
    ("Manly", "manly_beach", -33.7969, 151.2875, 70.6),
    ("Palm Beach ocean", "palm_beach_ocean", -33.5985, 151.3255, 66.0),
    ("Pittwater side", "palm_beach_pittwater_side", -33.5950, 151.3185, 256.2),
    ("Camp Cove", "camp_cove", -33.8392, 151.2783, None),
    ("Noosa", "noosa_main_beach", -26.3866, 153.0870, 25.7),
    ("Snapper Rocks", "snapper_rocks", -28.1632, 153.5500, 52.5),
    ("St Kilda", "st_kilda_beach", -37.8676, 144.9740, 234.9),
    ("Brisbane River", "brisbane_river_city", -27.4730, 153.0300, None),
]

# Places outside Australia, for world rows only. Their reference is the full-detail source.
EXTRA_SPOTS = [
    ("Unstad (Lofoten)", 68.2690, 13.5780),
    ("Thulusdhoo (Maldives)", 4.3725, 73.6535),
    ("Taveuni (Fiji), east of 180", -16.7900, -179.9970),
    ("Taveuni (Fiji), west of 180", -16.7900, 179.9990),   # its coast is across the meridian
    ("Pipeline (Oahu)", 21.6660, -158.0545),
    ("Hossegor (France)", 43.6730, -1.4436),
    ("Jeffreys Bay (South Africa)", -34.0320, 24.9330),
    ("Raglan, Manu Bay (New Zealand)", -37.8200, 174.8130),
]

# Bali, the first place the downloaded squares were for (#140); all three are in square s10e114
INDONESIA_SPOTS = [
    ("Uluwatu (Bali)", -8.8150, 115.0880),
    ("Keramas (Bali)", -8.5970, 115.3400),
    ("Padang Padang (Bali)", -8.8110, 115.1030),
]

# Where a coast crosses an edge the app reads across (build_squares.py): a 2 degree square's
# meridian and its parallel. Each point is on the crossing itself, chosen from the data with `spot`.
EDGE_SPOTS = [
    ("Lombok south coast, across 116 E", -8.8969, 116.0000),
    ("Santa Monica Bay, across 34 N", 34.0000, -118.4884),
]


def fail(message):
    sys.exit(f"FAILED: {message}")


# ---------------------------------------------------------------------------------------------
# Download and cache
# ---------------------------------------------------------------------------------------------

def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(1 << 20)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def fetch_source(offline, refresh):
    """Returns (zip path, {sha256, last_modified, downloaded, bytes}). Streams, never holds the file in memory."""
    CACHE.mkdir(exist_ok=True)
    path = CACHE / SOURCE_NAME
    sidecar = CACHE / (SOURCE_NAME + ".json")
    if offline and refresh:
        fail("--offline and --refresh cannot be used together")
    if refresh or not path.exists():
        if offline:
            fail(f"{path} is missing; run once without --offline")
        print(f"Downloading {SOURCE_URL}")
        part = CACHE / (SOURCE_NAME + ".part")
        digest = hashlib.sha256()
        request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=120) as response, open(part, "wb") as out:
            if not response.geturl().startswith(SOURCE_HOST):
                fail(f"the download was redirected to {response.geturl()}")
            last_modified = response.headers.get("Last-Modified")
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                digest.update(block)
                out.write(block)
        part.replace(path)
        meta = {
            "url": SOURCE_URL,
            "sha256": digest.hexdigest(),
            "last_modified": last_modified,
            "downloaded": datetime.date.today().isoformat(),
            "bytes": path.stat().st_size,
        }
        sidecar.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    elif not sidecar.exists():
        # A copy put in the cache by hand (curl -D writes the .headers file next to it)
        last_modified = None
        headers = CACHE / (SOURCE_NAME + ".headers")
        if headers.exists():
            for line in headers.read_text(encoding="latin-1").splitlines():
                if line.lower().startswith("last-modified:"):
                    last_modified = line.split(":", 1)[1].strip()
        print(f"Hashing {path}")
        meta = {
            "url": SOURCE_URL,
            "sha256": sha256_file(path),
            "last_modified": last_modified,
            "downloaded": datetime.date.fromtimestamp(path.stat().st_mtime).isoformat(),
            "bytes": path.stat().st_size,
        }
        sidecar.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    meta = json.loads(sidecar.read_text(encoding="utf-8"))
    if meta.get("bytes") != path.stat().st_size:
        fail(f"{path} does not match {sidecar.name}; delete both and download again")
    return path, meta


def source_date(meta):
    """The source file's own date (its Last-Modified), else the day it was downloaded"""
    if meta.get("last_modified"):
        try:
            return email.utils.parsedate_to_datetime(meta["last_modified"]).date().isoformat()
        except (TypeError, ValueError):
            pass
    return meta.get("downloaded", "unknown")


def extract_shapefile(zip_path, meta):
    """Copies lines.shp out of the zip, to a fixed name in .cache/, so it can be memory-mapped."""
    target = CACHE / SOURCE_MEMBER
    sidecar = CACHE / (SOURCE_MEMBER + ".json")
    if target.exists() and sidecar.exists():
        if json.loads(sidecar.read_text(encoding="utf-8")).get("source_sha256") == meta["sha256"]:
            return target
    with zipfile.ZipFile(zip_path) as archive:
        # By member name only, and written to our own path: the names in the zip are never used as paths
        names = [n for n in archive.namelist() if n == SOURCE_MEMBER or n.endswith("/" + SOURCE_MEMBER)]
        if len(names) != 1:
            fail(f"expected one {SOURCE_MEMBER} in {zip_path.name}, found {names}")
        size = archive.getinfo(names[0]).file_size
        if size > MAX_SHAPEFILE_BYTES:
            fail(f"{names[0]} is {size:,} bytes: not the coastline")
        print(f"Unpacking {names[0]} ({size // (1 << 20)} MB)")
        part = CACHE / (SOURCE_MEMBER + ".part")
        copied = 0
        with archive.open(names[0]) as member, open(part, "wb") as out:
            while True:
                block = member.read(4 << 20)
                if not block:
                    break
                copied += len(block)
                if copied > size:
                    fail(f"{names[0]} is larger than the zip says")
                out.write(block)
    part.replace(target)
    sidecar.write_text(json.dumps({"source_sha256": meta["sha256"], "bytes": target.stat().st_size}) + "\n",
                       encoding="utf-8")
    return target


# ---------------------------------------------------------------------------------------------
# The shapefile (ESRI PolyLine), read by hand
# ---------------------------------------------------------------------------------------------

_RECORD_HEAD = struct.Struct(">ii")       # record number, content length in 16-bit words
_POLYLINE_HEAD = struct.Struct("<i4dii")  # shape type, bbox (xmin ymin xmax ymax), parts, points


def open_shapefile(path):
    f = open(path, "rb")
    shp = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    if len(shp) < 100 or struct.unpack_from(">i", shp, 0)[0] != 9994:
        fail(f"{path} is not a shapefile")
    shape_type = struct.unpack_from("<i", shp, 32)[0]
    if shape_type != 3:
        fail(f"{path} holds shape type {shape_type}, not PolyLine (3)")
    return f, shp


def scan(shp, boxes, watch):
    """One pass over the records.

    boxes: region boxes in degrees, or None for everything, or [] for nothing.
    watch: [(south, west, north, east)] boxes; the lines touching each are returned too.
    Returns (offsets, counts, watched): the byte offset and point count of each line kept, and for
    each watch box a list of (offset, count).
    """
    size = len(shp)
    offsets = array.array("q")
    counts = array.array("i")
    watched = [[] for _ in watch]
    pos = 100
    records = 0
    while pos < size:
        if pos + 12 > size:
            fail(f"shapefile cut short at byte {pos}")
        _, words = _RECORD_HEAD.unpack_from(shp, pos)
        length = words * 2
        end = pos + 8 + length
        if length < 4 or end > size:
            fail(f"bad record length at byte {pos}")
        shape_type = struct.unpack_from("<i", shp, pos + 8)[0]
        records += 1
        if shape_type == 0:
            pos = end
            continue
        if shape_type != 3 or length < 44:
            fail(f"record at byte {pos} is shape type {shape_type}, not PolyLine")
        _, xmin, ymin, xmax, ymax, parts, points = _POLYLINE_HEAD.unpack_from(shp, pos + 8)
        if parts < 1 or points < parts or 44 + 4 * parts + 16 * points != length:
            fail(f"bad PolyLine record at byte {pos}")
        keep = boxes is None
        if not keep:
            for south, west, north, east in boxes:
                if ymax >= south and ymin <= north and xmax >= west and xmin <= east:
                    keep = True
                    break
        hits = None
        for index, (south, west, north, east) in enumerate(watch):
            if ymax >= south and ymin <= north and xmax >= west and xmin <= east:
                hits = hits or []
                hits.append(index)
        if keep or hits:
            first = pos + 8 + 44 + 4 * parts
            if parts == 1:
                pieces = [(first, points)]
            else:
                starts = list(struct.unpack_from(f"<{parts}i", shp, pos + 8 + 44)) + [points]
                if starts[0] != 0 or any(b < a for a, b in zip(starts, starts[1:])):
                    fail(f"bad part offsets at byte {pos}")
                pieces = [(first + 16 * a, b - a) for a, b in zip(starts, starts[1:])]
            for offset, count in pieces:
                if count < 2:
                    continue
                if keep:
                    offsets.append(offset)
                    counts.append(count)
                for index in hits or ():
                    watched[index].append((offset, count))
        pos = end
    return offsets, counts, watched, records


def chain(shp, offsets, counts):
    """Joins pieces where one ends exactly where another starts, as coastFacing()'s joined() does.

    The source cuts long coastlines into short pieces. Douglas-Peucker always keeps a line's end
    points, so simplifying piece by piece would keep a point at every cut. Returns the chains (each
    a list of piece indexes in order) and how many joins were made.
    """
    n = len(offsets)
    start_of = {}
    for i in range(n):
        offset = offsets[i]
        start_of.setdefault(shp[offset:offset + 16], i)
    following = array.array("i", [-1]) * n
    has_previous = bytearray(n)
    joins = 0
    for i in range(n):
        offset = offsets[i] + (counts[i] - 1) * 16
        j = start_of.get(shp[offset:offset + 16])
        if j is not None and j != i and not has_previous[j]:
            following[i] = j
            has_previous[j] = 1
            joins += 1
    del start_of

    visited = bytearray(n)
    chains = []

    def walk(i):
        current = []
        points = 0
        while i != -1 and not visited[i]:
            visited[i] = 1
            count = counts[i]
            if current and points + count - 1 > MAX_CHAIN_POINTS:
                chains.append(current)
                current = []
                points = 0
            points += count if not current else count - 1
            current.append(i)
            i = following[i]
        if current:
            chains.append(current)

    for i in range(n):          # lines with a free start, in file order
        if not has_previous[i]:
            walk(i)
    for i in range(n):          # what is left are closed rings (islands)
        if not visited[i]:
            walk(i)
    return chains, joins


def read_way(shp, offset, count):
    """A source line as [(lat, lng)] doubles, with land on the left"""
    values = array.array("d")
    values.frombytes(shp[offset:offset + 16 * count])
    if sys.byteorder == "big":
        values.byteswap()
    way = list(zip(values[1::2], values[0::2]))
    if SOURCE_LAND_ON_RIGHT:
        way.reverse()
    return way


# ---------------------------------------------------------------------------------------------
# Worker processes: simplify, quantise, cut at tile edges, encode
# ---------------------------------------------------------------------------------------------

_WORKER = {}


def _init_worker(shp_path, tolerances, configs, verify):
    f = open(shp_path, "rb")
    _WORKER["file"] = f
    _WORKER["shp"] = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    _WORKER["tolerances"] = tolerances   # ascending, in metres
    _WORKER["configs"] = configs         # [(tolerance index, scale, tiles per degree)]
    _WORKER["verify"] = verify


def _importance(xs, ys, prune):
    """Douglas-Peucker in one pass: for each point, the tolerance below which it is kept.

    A point is kept at tolerance t exactly when its importance is above t, which gives the same
    line as running Douglas-Peucker at t. Distances are metres to the segment, in the same flat
    projection coastFacing() uses. Spans whose furthest point is within [prune] metres are left
    at 0: no tolerance asked for keeps them.
    """
    n = len(xs)
    importance = [0.0] * n
    importance[0] = importance[n - 1] = math.inf
    if n < 3:
        return importance
    kx_base = cf.METRES_PER_DEGREE_LNG / SOURCE_SCALE
    ky = cf.METRES_PER_DEGREE_LAT / SOURCE_SCALE
    to_radians = math.pi / 180.0 / SOURCE_SCALE
    cos = math.cos
    sqrt = math.sqrt
    stack = [(0, n - 1, math.inf)]
    while stack:
        i, j, parent = stack.pop()
        ax = xs[i]
        ay = ys[i]
        kx = kx_base * cos(ay * to_radians)
        dx = (xs[j] - ax) * kx
        dy = (ys[j] - ay) * ky
        l2 = dx * dx + dy * dy
        best = -1.0
        best_index = -1
        if l2 == 0.0:
            for m in range(i + 1, j):
                px = (xs[m] - ax) * kx
                py = (ys[m] - ay) * ky
                d = px * px + py * py
                if d > best:
                    best = d
                    best_index = m
        else:
            inverse = 1.0 / l2
            for m in range(i + 1, j):
                px = (xs[m] - ax) * kx
                py = (ys[m] - ay) * ky
                t = px * dx + py * dy
                if t <= 0.0:
                    d = px * px + py * py
                elif t >= l2:
                    qx = px - dx
                    qy = py - dy
                    d = qx * qx + qy * qy
                else:
                    c = px * dy - py * dx
                    d = c * c * inverse
                if d > best:
                    best = d
                    best_index = m
        distance = sqrt(best)
        if distance > parent:
            distance = parent
        importance[best_index] = distance
        if distance <= prune:
            continue
        if best_index - i > 1:
            stack.append((i, best_index, distance))
        if j - best_index > 1:
            stack.append((best_index, j, distance))
    return importance


def _append_varint(out, value):
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def _encode_way(out, ys, xs, ylo, xlo):
    """count, the first point from the tile's south-west corner, then zig-zag deltas"""
    append = out.append
    _append_varint(out, len(ys))
    _append_varint(out, ys[0] - ylo)
    _append_varint(out, xs[0] - xlo)
    py = ys[0]
    px = xs[0]
    for i in range(1, len(ys)):
        y = ys[i]
        x = xs[i]
        d = y - py
        z = (d << 1) ^ (d >> 63)
        if z < 0x80:
            append(z)
        else:
            _append_varint(out, z)
        d = x - px
        z = (d << 1) ^ (d >> 63)
        if z < 0x80:
            append(z)
        else:
            _append_varint(out, z)
        py = y
        px = x


def _read_varint(data, pos, end):
    value = 0
    shift = 0
    while True:
        if pos >= end or shift > 28:
            raise ValueError("bad varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


def decode_ways(data, ylo, xlo, unit):
    """A tile's ways, as [(ys, xs)] in whole-world units. Raises ValueError on anything wrong."""
    end = len(data)
    way_count, pos = _read_varint(data, 0, end)
    if way_count < 1:
        raise ValueError("a tile with no way")
    yhi = ylo + unit
    xhi = xlo + unit
    ways = []
    for _ in range(way_count):
        count, pos = _read_varint(data, pos, end)
        if count < 2:
            raise ValueError("a way of fewer than 2 points")
        y, pos = _read_varint(data, pos, end)
        x, pos = _read_varint(data, pos, end)
        y += ylo
        x += xlo
        ys = [y]
        xs = [x]
        for _ in range(count - 1):
            z, pos = _read_varint(data, pos, end)
            y += (z >> 1) ^ -(z & 1)
            z, pos = _read_varint(data, pos, end)
            x += (z >> 1) ^ -(z & 1)
            ys.append(y)
            xs.append(x)
        if min(ys) < ylo or max(ys) > yhi or min(xs) < xlo or max(xs) > xhi:
            raise ValueError("a point outside its tile")
        ways.append((ys, xs))
    if pos != end:
        raise ValueError("bytes after the last way")
    return ways


def _cut(ys, xs, unit, max_row, max_col, columns, tiles, cuts, verify):
    """Cuts one line at tile edges and appends each piece, encoded, to its tile.

    Where the line crosses a tile edge a cut point is added: exact on the edge crossed, the other
    coordinate rounded. It ends one piece and starts the next, so both tiles hold the identical
    point and coastFacing() joins them again. Every piece lies inside its tile, edges included.
    """
    key = -1
    ylo = yhi = xlo = xhi = 0
    piece_y = []
    piece_x = []
    double_unit = 2 * unit
    y0 = ys[0]
    x0 = xs[0]

    def flush():
        entry = tiles.get(key)
        if entry is None:
            entry = tiles[key] = [bytearray(), 0, 0]
        start = len(entry[0])
        _encode_way(entry[0], piece_y, piece_x, ylo, xlo)
        entry[1] += 1
        entry[2] += len(piece_y)
        if verify:
            _check_way(entry[0], start, piece_y, piece_x, ylo, xlo, unit)

    for i in range(1, len(ys)):
        y1 = ys[i]
        x1 = xs[i]
        if ylo <= y1 < yhi and xlo <= x1 < xhi:
            # The usual case: the next point is in the piece's own tile
            piece_y.append(y1)
            piece_x.append(x1)
            y0 = y1
            x0 = x1
            continue
        stops = []
        if y1 != y0:
            low, high = (y0, y1) if y0 < y1 else (y1, y0)
            edge = (low // unit + 1) * unit
            while edge < high:
                t = (edge - y0) / (y1 - y0)
                stops.append((t, edge, x0 + round((x1 - x0) * t)))
                edge += unit
        if x1 != x0:
            low, high = (x0, x1) if x0 < x1 else (x1, x0)
            edge = (low // unit + 1) * unit
            while edge < high:
                t = (edge - x0) / (x1 - x0)
                stops.append((t, y0 + round((y1 - y0) * t), edge))
                edge += unit
        stops.sort()
        stops.append((1.0, y1, x1))
        ya = y0
        xa = x0
        for _, yb, xb in stops:
            if ya == yb and xa == xb:
                continue
            # The tile of this stretch's middle; a stretch along an edge goes to the tile above or right
            row = (ya + yb) // double_unit
            column = (xa + xb) // double_unit
            if row > max_row:
                row = max_row
            if column > max_col:
                column = max_col
            k = row * columns + column
            if k != key:
                if key != -1:
                    flush()
                    cuts.append(ya)
                    cuts.append(xa)
                key = k
                ylo = row * unit
                yhi = ylo + unit
                xlo = column * unit
                xhi = xlo + unit
                piece_y = [ya]
                piece_x = [xa]
            piece_y.append(yb)
            piece_x.append(xb)
            ya = yb
            xa = xb
        y0 = y1
        x0 = x1
    if key != -1:
        flush()


def _check_way(buffer, start, ys, xs, ylo, xlo, unit):
    """Reads back the way just written: the round trip, in the worker"""
    end = len(buffer)
    count, pos = _read_varint(buffer, start, end)
    y, pos = _read_varint(buffer, pos, end)
    x, pos = _read_varint(buffer, pos, end)
    y += ylo
    x += xlo
    ok = count == len(ys) and y == ys[0] and x == xs[0]
    i = 1
    while ok and i < count:
        z, pos = _read_varint(buffer, pos, end)
        y += (z >> 1) ^ -(z & 1)
        z, pos = _read_varint(buffer, pos, end)
        x += (z >> 1) ^ -(z & 1)
        ok = y == ys[i] and x == xs[i]
        i += 1
    if not ok or pos != end:
        raise AssertionError("a way did not read back as written")
    if min(ys) < ylo or max(ys) > ylo + unit or min(xs) < xlo or max(xs) > xlo + unit:
        raise AssertionError("a piece lies outside its tile")


def _work(batch):
    """Simplifies and encodes a batch of chains. Returns per-config tiles, cut points and counts."""
    piece_offsets, piece_counts, chain_lengths = batch
    shp = _WORKER["shp"]
    tolerances = _WORKER["tolerances"]
    configs = _WORKER["configs"]
    verify = _WORKER["verify"]
    positive = [t for t in tolerances if t > 0]
    prune = min(positive) if positive else math.inf

    tiles = [dict() for _ in configs]
    cuts = [array.array("i") for _ in configs]
    points_in = 0
    saved = [0] * len(tolerances)   # points at a source cut that joining let the simplifier drop
    long_segments = 0

    # Configs grouped by (tolerance, scale), so each line is quantised once per pair
    groups = {}
    for index, (tolerance_index, scale, per_degree) in enumerate(configs):
        groups.setdefault((tolerance_index, scale), []).append((index, per_degree))

    position = 0
    for length in chain_lengths:
        xs = []
        ys = []
        join_at = []
        for k in range(position, position + length):
            values = array.array("d")
            values.frombytes(shp[piece_offsets[k]:piece_offsets[k] + 16 * piece_counts[k]])
            if sys.byteorder == "big":
                values.byteswap()
            x = values[0::2]
            y = values[1::2]
            if xs:
                join_at.append(len(xs) - 1)
                x = x[1:]
                y = y[1:]
            xs.extend(x)
            ys.extend(y)
        position += length
        xs = [round(v * SOURCE_SCALE) for v in xs]
        ys = [round(v * SOURCE_SCALE) for v in ys]
        if SOURCE_LAND_ON_RIGHT:
            xs.reverse()
            ys.reverse()
            join_at = [len(xs) - 1 - k for k in join_at]
        if min(ys) < -90 * SOURCE_SCALE or max(ys) > 90 * SOURCE_SCALE \
                or min(xs) < -180 * SOURCE_SCALE or max(xs) > 180 * SOURCE_SCALE:
            raise AssertionError("a source coordinate is out of range")
        points_in += len(xs)

        importance = _importance(xs, ys, prune) if positive else None
        kept = range(len(xs))
        for tolerance_index, tolerance in enumerate(tolerances):
            if tolerance > 0:
                kept = [k for k in kept if importance[k] > tolerance]
                saved[tolerance_index] += sum(1 for k in join_at if importance[k] <= tolerance)
            for scale in SCALES:
                group = groups.get((tolerance_index, scale))
                if not group:
                    continue
                divisor = SOURCE_SCALE // scale
                half = divisor // 2
                y_shift = 90 * scale
                x_shift = 180 * scale
                qy = []
                qx = []
                last_y = last_x = None
                for k in kept:
                    y = (ys[k] + half) // divisor + y_shift
                    x = (xs[k] + half) // divisor + x_shift
                    if y != last_y or x != last_x:
                        qy.append(y)
                        qx.append(x)
                        last_y = y
                        last_x = x
                if len(qy) < 2:
                    continue
                for a, b in zip(qx, qx[1:]):
                    if abs(b - a) > x_shift:
                        long_segments += 1
                for index, per_degree in group:
                    _cut(qy, qx, scale // per_degree, 180 * per_degree - 1, 360 * per_degree - 1,
                         360 * per_degree, tiles[index], cuts[index], verify)

    packed = [{key: (bytes(entry[0]), entry[1], entry[2]) for key, entry in config.items()} for config in tiles]
    return packed, [c.tobytes() for c in cuts], points_in, saved, long_segments


def _compress(blocks):
    return [zlib.compress(block, 9) for block in blocks]


# ---------------------------------------------------------------------------------------------
# The asset: writing
# ---------------------------------------------------------------------------------------------

def tile_in_boxes(key, per_degree, boxes):
    """True when the tile lies inside one of the coverage boxes (whole degrees)"""
    row, column = divmod(key, 360 * per_degree)
    south = row / per_degree - 90
    west = column / per_degree - 180
    north = south + 1 / per_degree
    east = west + 1 / per_degree
    for box_south, box_west, box_north, box_east in boxes:
        if south >= box_south and north <= box_north and west >= box_west and east <= box_east:
            return True
    return False


def asset_bytes(label, scale, per_degree, boxes, tiles):
    """tiles: [(key, compressed, raw length)] in ascending key order. Returns (header + directory, data blocks)."""
    label_bytes = label.encode("utf-8")
    count = len(tiles)
    directory = zlib.compress(
        struct.pack(f">{count}i", *(key for key, _, _ in tiles))
        + struct.pack(f">{count}i", *(len(compressed) for _, compressed, _ in tiles))
        + struct.pack(f">{count}i", *(raw for _, _, raw in tiles)), 9)
    head = bytearray()
    head += MAGIC
    head += struct.pack(">H", FORMAT_VERSION)
    head += struct.pack(">H", len(label_bytes)) + label_bytes
    head += struct.pack(">I", scale)
    head += struct.pack(">B", per_degree)
    head += struct.pack(">B", len(boxes))
    for south, west, north, east in boxes:
        head += struct.pack(">4i", south * scale, west * scale, north * scale, east * scale)
    head += struct.pack(">I", count)
    head += struct.pack(">I", len(directory))
    head += directory
    return bytes(head), [compressed for _, compressed, _ in tiles]


def write_asset(path, head, blocks):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as out:
        out.write(head)
        for block in blocks:
            out.write(block)


# ---------------------------------------------------------------------------------------------
# The asset: reading. CoastlineIndex.kt does the same in the app.
# ---------------------------------------------------------------------------------------------

# The reader's limits, as CoastlineIndex.kt has them
MAX_TILES = 200_000
MAX_TILE_BYTES = 2 << 20
MAX_TILE_RAW_BYTES = 4 << 20


def inflate_exactly(data, size):
    """A zlib block that must give exactly [size] bytes and use every byte of [data]"""
    inflater = zlib.decompressobj()
    raw = inflater.decompress(data, size + 1)
    if len(raw) != size or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise ValueError("a block inflated to the wrong size")
    return raw


class Coastline:
    """Reads an NFCL file. [data] is bytes or a memory map."""

    def __init__(self, data):
        self.data = data
        size = len(data)
        if size < 8 or data[0:4] != MAGIC:
            raise ValueError("not a coastline file")
        version, label_length = struct.unpack_from(">HH", data, 4)
        if version != FORMAT_VERSION:
            raise ValueError(f"unsupported version {version}")
        pos = 8
        self.label = bytes(data[pos:pos + label_length]).decode("utf-8")
        pos += label_length
        self.scale, self.per_degree, box_count = struct.unpack_from(">IBB", data, pos)
        pos += 6
        if self.scale not in SCALES or self.per_degree not in TILES_PER_DEGREE or box_count < 1:
            raise ValueError("bad scale, tile size or coverage count")
        self.unit = self.scale // self.per_degree
        self.columns = 360 * self.per_degree
        self.rows = 180 * self.per_degree
        self.boxes = []
        for _ in range(box_count):
            south, west, north, east = struct.unpack_from(">4i", data, pos)
            pos += 16
            if not (-90 * self.scale <= south < north <= 90 * self.scale
                    and -180 * self.scale <= west < east <= 180 * self.scale):
                raise ValueError("a coverage box is out of range")
            if any(v % self.unit for v in (south, west, north, east)):
                raise ValueError("a coverage box is not on tile edges")
            self.boxes.append((south, west, north, east))
        count, directory_length = struct.unpack_from(">II", data, pos)
        pos += 8
        if not 1 <= count <= MAX_TILES or directory_length > size - pos:
            raise ValueError("bad tile count or directory length")
        directory = inflate_exactly(bytes(data[pos:pos + directory_length]), 12 * count)
        pos += directory_length
        self.keys = list(struct.unpack_from(f">{count}i", directory, 0))
        self.lengths = list(struct.unpack_from(f">{count}i", directory, 4 * count))
        self.raw_lengths = list(struct.unpack_from(f">{count}i", directory, 8 * count))
        self.offsets = []
        for index in range(count):
            if index and self.keys[index] <= self.keys[index - 1]:
                raise ValueError("tile keys are not ascending")
            if not 0 <= self.keys[index] < self.rows * self.columns:
                raise ValueError("a tile key is outside the grid")
            if not 0 < self.lengths[index] <= MAX_TILE_BYTES or not 0 < self.raw_lengths[index] <= MAX_TILE_RAW_BYTES:
                raise ValueError("a tile length is out of range")
            self.offsets.append(pos)
            pos += self.lengths[index]
        if pos != size:
            raise ValueError("the data does not end after the last tile")
        self.index_of = {key: index for index, key in enumerate(self.keys)}
        self.directory_bytes = directory_length
        self.data_start = self.offsets[0] if count else pos

    def tile_bounds(self, index):
        row, column = divmod(self.keys[index], self.columns)
        return row * self.unit, column * self.unit

    def tile(self, index):
        """The ways of a tile, as [(ys, xs)] in whole-world units"""
        offset = self.offsets[index]
        raw = inflate_exactly(bytes(self.data[offset:offset + self.lengths[index]]), self.raw_lengths[index])
        ylo, xlo = self.tile_bounds(index)
        return decode_ways(raw, ylo, xlo, self.unit)

    def _reach_box(self, latitude, longitude, reach):
        """(south, north, [(west, east)]) in degrees: the box round the point, split at 180"""
        d_lat = reach / cf.METRES_PER_DEGREE_LAT
        south = max(-90.0, latitude - d_lat)
        north = min(90.0, latitude + d_lat)
        cosine = math.cos(math.radians(latitude))
        if cosine < 0.01:
            return south, north, [(-180.0, 180.0)]
        d_lng = reach / (cf.METRES_PER_DEGREE_LNG * cosine)
        west = longitude - d_lng
        east = longitude + d_lng
        if west < -180.0:
            return south, north, [(west + 360.0, 180.0), (-180.0, east)]
        if east > 180.0:
            return south, north, [(west, 180.0), (-180.0, east - 360.0)]
        return south, north, [(west, east)]

    def covers(self, latitude, longitude, reach=REACH_METRES):
        """True when the whole reach of the point is inside the coverage"""
        if not (math.isfinite(latitude) and math.isfinite(longitude)):
            return False
        if abs(latitude) > 90 or abs(longitude) > 180:
            return False
        south, north, spans = self._reach_box(latitude, longitude, reach)
        for west, east in spans:
            inside = False
            for box_south, box_west, box_north, box_east in self.boxes:
                if (south * self.scale >= box_south and north * self.scale <= box_north
                        and west * self.scale >= box_west and east * self.scale <= box_east):
                    inside = True
                    break
            if not inside:
                return False
        return True

    def tiles_near(self, latitude, longitude, reach=REACH_METRES):
        """Directory indexes of the tiles that hold coastline within reach of the point's box"""
        south, north, spans = self._reach_box(latitude, longitude, reach)
        first_row = min(self.rows - 1, int((south + 90) * self.per_degree))
        last_row = min(self.rows - 1, int((north + 90) * self.per_degree))
        found = []
        for west, east in spans:
            first_column = min(self.columns - 1, int((west + 180) * self.per_degree))
            last_column = min(self.columns - 1, int((east + 180) * self.per_degree))
            for row in range(first_row, last_row + 1):
                for column in range(first_column, last_column + 1):
                    index = self.index_of.get(row * self.columns + column)
                    if index is not None and index not in found:
                        found.append(index)
        return sorted(found)

    def ways_near(self, latitude, longitude, reach=REACH_METRES):
        """The ways within reach of the point as [(lat, lng)], or None outside the coverage"""
        if not self.covers(latitude, longitude, reach):
            return None
        ways = []
        scale = self.scale
        for index in self.tiles_near(latitude, longitude, reach):
            for ys, xs in self.tile(index):
                ways.append([((y - 90 * scale) / scale, (x - 180 * scale) / scale) for y, x in zip(ys, xs)])
        return crop(ways, latitude, longitude, reach)


def crop(ways, latitude, longitude, reach):
    """Each way cut down to its runs of segments that come within [reach] metres of the point.

    A run keeps the way's own points, so a run that reaches a way's end still joins the next way.
    coastFacing() needs only what is within 1,150 m (1 km out to sea and the 150 m span).
    """
    kx = cf.METRES_PER_DEGREE_LNG * math.cos(math.radians(latitude))
    ky = cf.METRES_PER_DEGREE_LAT
    reach_squared = reach * reach
    result = []
    for way in ways:
        local = []
        for lat, lng in way:
            d_lng = lng - longitude
            if d_lng > 180:
                d_lng -= 360
            if d_lng < -180:
                d_lng += 360
            local.append((d_lng * kx, (lat - latitude) * ky))
        run = None
        for i in range(len(way) - 1):
            ax, ay = local[i]
            bx, by = local[i + 1]
            dx = bx - ax
            dy = by - ay
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 == 0.0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / l2))
            px = ax + t * dx
            py = ay + t * dy
            if px * px + py * py <= reach_squared:
                if run is None:
                    run = [way[i]]
                run.append(way[i + 1])
            elif run is not None:
                result.append(run)
                run = None
        if run is not None:
            result.append(run)
    return result


# ---------------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------------

def fixture_facing(name, latitude, longitude):
    """coastFacing() on an Overpass capture of app/src/test/resources/coastline/"""
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    ways = [[(p["lat"], p["lon"]) for p in element.get("geometry", [])] for element in data.get("elements", [])]
    return cf.coast_facing(latitude, longitude, ways)


def check_port():
    """The Python port must give the app's own answers on the captures"""
    for title, name, latitude, longitude, expected in BEACHES:
        facing = fixture_facing(name, latitude, longitude)
        if expected is None:
            if facing.state != cf.UNKNOWN:
                fail(f"coast_facing.py: {title} should be unknown, is {facing.state}")
        elif facing.degrees is None or cf.angle_difference(facing.degrees, expected) > 0.1:
            fail(f"coast_facing.py: {title} should face {expected}, faces {facing.degrees}")
    print("Port check: coast_facing.py matches the nine captures")


def watch_boxes(points, reach=REACH_METRES):
    """The boxes round each point to pick source lines from, and which point each box belongs to.

    A point within reach of 180 degrees gets a second box on the other side of it.
    """
    boxes = []
    owners = []
    for index, (latitude, longitude) in enumerate(points):
        d_lat = reach / cf.METRES_PER_DEGREE_LAT
        d_lng = reach / (cf.METRES_PER_DEGREE_LNG * max(0.01, math.cos(math.radians(latitude))))
        south = latitude - d_lat
        north = latitude + d_lat
        for shift in (0, 360, -360):
            west = longitude - d_lng + shift
            east = longitude + d_lng + shift
            if east >= -180 and west <= 180:
                boxes.append((south, west, north, east))
                owners.append(index)
    return boxes, owners


def watched_by_point(watched, owners, count):
    """scan()'s lists per box, put back together per point"""
    pieces = [[] for _ in range(count)]
    for found, owner in zip(watched, owners):
        for piece in found:
            if piece not in pieces[owner]:
                pieces[owner].append(piece)
    return pieces


def source_facing(shp, pieces, latitude, longitude):
    """The facing from the full-detail source lines near a point"""
    ways = [read_way(shp, offset, count) for offset, count in pieces]
    return cf.coast_facing(latitude, longitude, crop(ways, latitude, longitude, REACH_METRES))


def check_orientation(references):
    """A source drawn the other way round (land on the right) would face 180 degrees off"""
    for (title, name, latitude, longitude, expected), facing in zip(BEACHES, references):
        if expected is None or facing.degrees is None:
            continue
        if cf.angle_difference(facing.degrees, expected) > 90:
            fail(f"orientation: {title} faces {facing.degrees:.1f} in the source, {expected} in the capture")
    print("Orientation check: the source has land on the left at the nine beaches")


def verify_asset(reader, expected_ways, expected_points, cut_points, every=1):
    """Decodes tiles (every one, or a sample) and checks the counts and that cut points pair up.

    Returns (ways, points, paired, cut count) for the tiles decoded.
    """
    ways = 0
    points = 0
    starts = Counter()
    ends = Counter()
    for index in range(0, len(reader.keys), every):
        for ys, xs in reader.tile(index):
            ways += 1
            points += len(ys)
            if every == 1:
                starts[(ys[0], xs[0])] += 1
                ends[(ys[-1], xs[-1])] += 1
    paired = total = 0
    if every == 1:
        if ways != expected_ways or points != expected_points:
            fail(f"read back {ways} ways and {points} points, wrote {expected_ways} and {expected_points}")
        scale = reader.scale
        wanted = Counter()
        for i in range(0, len(cut_points), 2):
            y = cut_points[i]
            x = cut_points[i + 1]
            # A cut on the edge of the coverage has lost one of its two pieces: only those inside count
            for south, west, north, east in reader.boxes:
                if south < y - 90 * scale < north and west < x - 180 * scale < east:
                    wanted[(y, x)] += 1
                    break
        for point, count in wanted.items():
            total += count
            if starts[point] >= count and ends[point] >= count:
                paired += count
        if paired != total:
            fail(f"cut points paired: {paired} of {total}")
    return ways, points, paired, total


def peak_memory_mb():
    """This process's peak memory (not the workers'), or None when it cannot be read"""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return counters.PeakWorkingSetSize / (1 << 20)
            return None
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak / (1 << 20) if sys.platform == "darwin" else peak / 1024
    except Exception:  # only a figure for the report
        return None


# ---------------------------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------------------------

class Build:
    """One pass over the source for a set of configs: tiles, cut points and counts for each"""

    def __init__(self, shp_path, shp, boxes, watch, tolerances, configs, jobs, verify=True):
        started = time.time()
        offsets, counts, self.watched, records = scan(shp, boxes, watch)
        self.records = records
        self.lines = len(offsets)
        self.source_points = sum(counts)
        print(f"Source: {records:,} records; {self.lines:,} lines and {self.source_points:,} points kept "
              f"({time.time() - started:.0f} s)")
        if not self.lines:
            fail("no coastline in the region")
        started = time.time()
        chains, self.joins = chain(shp, offsets, counts)
        self.chains = len(chains)
        print(f"Joined: {self.chains:,} lines after {self.joins:,} joins ({time.time() - started:.0f} s)")

        batches = []
        batch = (array.array("q"), array.array("i"), array.array("i"))
        size = 0
        for pieces in chains:
            for i in pieces:
                batch[0].append(offsets[i])
                batch[1].append(counts[i])
                size += counts[i]
            batch[2].append(len(pieces))
            if size >= BATCH_POINTS:
                batches.append(batch)
                batch = (array.array("q"), array.array("i"), array.array("i"))
                size = 0
        if size:
            batches.append(batch)
        del chains

        self.tolerances = tolerances
        self.configs = configs
        self.tiles = [dict() for _ in configs]      # key -> [bytearray, ways, points]
        self.cuts = [array.array("i") for _ in configs]
        self.points_in = 0
        self.saved = [0] * len(tolerances)
        long_segments = 0
        started = time.time()
        self.pool = ProcessPoolExecutor(max_workers=jobs, initializer=_init_worker,
                                        initargs=(str(shp_path), tolerances, configs, verify))
        # map() keeps the batches in order, so the output does not depend on --jobs
        for done, (packed, cuts, points_in, saved, long_count) in enumerate(self.pool.map(_work, batches), 1):
            for index, tiles in enumerate(packed):
                target = self.tiles[index]
                for key, (data, ways, points) in tiles.items():
                    entry = target.get(key)
                    if entry is None:
                        target[key] = [bytearray(data), ways, points]
                    else:
                        entry[0] += data
                        entry[1] += ways
                        entry[2] += points
                self.cuts[index].frombytes(cuts[index])
            self.points_in += points_in
            self.saved = [a + b for a, b in zip(self.saved, saved)]
            long_segments += long_count
            if done % 50 == 0 or done == len(batches):
                print(f"  simplified {done}/{len(batches)} batches ({time.time() - started:.0f} s)", flush=True)
        if long_segments:
            fail(f"{long_segments} segments span more than 180 degrees of longitude")
        self.compressed = [dict() for _ in configs]  # key -> (compressed, raw length)

    def compress(self, index, keys):
        """Deflates the tiles of a config (those not done yet), in the worker processes"""
        store = self.compressed[index]
        todo = [key for key in keys if key not in store]
        raws = []
        for key in todo:
            data, ways, _ = self.tiles[index][key]
            head = bytearray()
            _append_varint(head, ways)
            raws.append(bytes(head) + bytes(data))
        groups = []
        group = []
        size = 0
        for raw in raws:
            group.append(raw)
            size += len(raw)
            if size >= 4 << 20:
                groups.append(group)
                group = []
                size = 0
        if group:
            groups.append(group)
        position = 0
        for group, results in zip(groups, self.pool.map(_compress, groups)):
            for raw, compressed in zip(group, results):
                store[todo[position]] = (compressed, len(raw))
                position += 1

    def asset(self, index, region, boxes, label_date):
        """Returns (head, blocks, stats) for one config and coverage"""
        tolerance_index, scale, per_degree = self.configs[index]
        keys = sorted(key for key in self.tiles[index] if tile_in_boxes(key, per_degree, boxes))
        self.compress(index, keys)
        store = self.compressed[index]
        tiles = [(key, store[key][0], store[key][1]) for key in keys]
        tolerance = self.tolerances[tolerance_index]
        label = (f"osmdata coastlines-split-4326 {label_date}; douglas-peucker {tolerance:g} m; "
                 f"1e{len(str(scale)) - 1}; {region}; tiles {1 / per_degree:g} deg")
        head, blocks = asset_bytes(label, scale, per_degree, boxes, tiles)
        compressed_sizes = sorted(len(b) for b in blocks)
        raw_sizes = sorted(raw for _, _, raw in tiles)
        stats = {
            "label": label,
            "tiles": len(tiles),
            "ways": sum(self.tiles[index][key][1] for key in keys),
            "points": sum(self.tiles[index][key][2] for key in keys),
            "head_bytes": len(head),
            "data_bytes": sum(compressed_sizes),
            "file_bytes": len(head) + sum(compressed_sizes),
            "largest": compressed_sizes[-1] if tiles else 0,
            "largest_raw": raw_sizes[-1] if tiles else 0,
            "p99": compressed_sizes[int(0.99 * (len(tiles) - 1))] if tiles else 0,
            "p99_raw": raw_sizes[int(0.99 * (len(tiles) - 1))] if tiles else 0,
        }
        return head, blocks, stats

    def close(self):
        self.pool.shutdown()


def reader_facing(reader, latitude, longitude):
    """The facing through the asset, as the app will work it out; None outside the coverage"""
    ways = reader.ways_near(latitude, longitude)
    if ways is None:
        return None
    return cf.coast_facing(latitude, longitude, ways)


def describe(facing):
    if facing is None:
        return "outside coverage"
    if facing.degrees is None:
        return f"{facing.state} ({facing.side()})"
    return f"{facing.degrees:.1f}° {facing.state} (agree {facing.agreement:.3f}; {facing.side()})"


def kb(value):
    return f"{value / 1024:,.0f}"


def region_boxes(args_region, args_bbox, per_degree):
    """(name, boxes in whole degrees). Custom boxes are widened to whole degrees."""
    if args_bbox:
        boxes = []
        for text in args_bbox:
            try:
                south, west, north, east = (float(v) for v in text.split(","))
            except ValueError:
                fail(f"--bbox takes S,W,N,E, got {text!r}")
            box = (max(-90, math.floor(south)), max(-180, math.floor(west)),
                   min(90, math.ceil(north)), min(180, math.ceil(east)))
            if box[0] >= box[2] or box[1] >= box[3]:
                fail(f"--bbox {text!r} is empty")
            boxes.append(box)
        name = "bbox " + " ".join(",".join(str(v) for v in box) for box in boxes)
        return name, boxes
    return args_region, REGIONS[args_region]


def open_source(args):
    zip_path, meta = fetch_source(args.offline, args.refresh)
    shp_path = extract_shapefile(zip_path, meta)
    handle, shp = open_shapefile(shp_path)
    return meta, shp_path, handle, shp


def spots_for(regions):
    spots = [(title, latitude, longitude) for title, _, latitude, longitude, _ in BEACHES]
    if "world" in regions:
        spots += EXTRA_SPOTS + INDONESIA_SPOTS + EDGE_SPOTS
    return spots


def measure(args):
    check_port()
    started = time.time()
    meta, shp_path, handle, shp = open_source(args)
    regions = args.regions.split(",")
    for region in regions:
        if region not in REGIONS:
            fail(f"unknown region {region!r}")
    tolerances = sorted(float(t) for t in args.tolerances.split(","))
    per_degrees = sorted({round(1 / float(d)) for d in args.tile_degrees.split(",")}, reverse=True)
    if any(p not in TILES_PER_DEGREE for p in per_degrees):
        fail("--tile-degrees takes 1, 0.5 or 0.25")
    configs = [(ti, SCALES[0], p) for ti in range(len(tolerances)) for p in per_degrees]
    positive = [ti for ti, t in enumerate(tolerances) if t > 0]
    fine_index = None
    if positive:
        # One row at 1e-6 degrees, at the smallest tolerance that simplifies, to show what 1e-5 costs
        fine_index = len(configs)
        configs.append((positive[0], SCALES[1], min(per_degrees)))

    spots = spots_for(regions)
    boxes = None if "world" in regions else [b for r in regions for b in REGIONS[r]]
    watch, owners = watch_boxes([(lat, lng) for _, lat, lng in spots])
    build = Build(shp_path, shp, boxes, watch, tolerances, configs, args.jobs)
    near = watched_by_point(build.watched, owners, len(spots))
    references = [source_facing(shp, pieces, lat, lng) for (_, lat, lng), pieces in zip(spots, near)]
    check_orientation(references[:len(BEACHES)])
    fixtures = [fixture_facing(name, lat, lng) for _, name, lat, lng, _ in BEACHES]
    label_date = source_date(meta)

    out = []
    out.append(f"Source: `{SOURCE_NAME}`, dated {label_date}, SHA-256 `{meta['sha256']}`.")
    out.append(f"{build.records:,} records, {build.lines:,} lines, {build.source_points:,} points. "
               f"Joined into {build.chains:,} lines ({build.joins:,} joins).")
    saved = ", ".join(f"{tolerances[ti]:g} m: {build.saved[ti]:,}" for ti in positive)
    out.append(f"Points at a source cut that joining let the simplifier drop: {saved or 'none'}.")
    out.append("")
    out.append("**Table 1: size.** File is what the APK grows by (the tiles are already deflated).")
    out.append("")
    out.append("| Region | Tolerance (m) | Scale | Tile (°) | Points | Tiles | Directory KB | Data KB | **File KB** "
               "| Largest tile KB (deflated / raw) | 99% tile KB (deflated / raw) | Directory heap KB |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    accuracy = []
    detail = []
    scratch = CACHE / "measure"
    scratch.mkdir(exist_ok=True)
    for region in regions:
        region_spots = spots if region == "world" else spots[:len(BEACHES)]
        for index, (ti, scale, per_degree) in enumerate(configs):
            head, blocks, stats = build.asset(index, region, REGIONS[region], label_date)
            if stats["points"] < MIN_POINTS[region] and tolerances[ti] == min(tolerances):
                fail(f"{region}: only {stats['points']} points")
            path = scratch / f"{region}-{tolerances[ti]:g}m-{per_degree}-{scale}.nfcl"
            write_asset(path, head, blocks)
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                reader = Coastline(data)
                # Every tile of a regional file is read back; a world file is sampled (its ways were
                # each read back by the worker that wrote them)
                full = region != "world" or args.verify_all
                _, _, paired, total = verify_asset(reader, stats["ways"], stats["points"], build.cuts[index],
                                                   1 if full else 50)
                facings = [reader_facing(reader, lat, lng) for _, lat, lng in region_spots]
                del reader
            if not args.keep:
                path.unlink()
            out.append(
                f"| {region} | {tolerances[ti]:g} | 1e{len(str(scale)) - 1} | {1 / per_degree:g} "
                f"| {stats['points']:,} | {stats['tiles']:,} | {kb(stats['head_bytes'])} | {kb(stats['data_bytes'])} "
                f"| **{kb(stats['file_bytes'])}** | {kb(stats['largest'])} / {kb(stats['largest_raw'])} "
                f"| {kb(stats['p99'])} / {kb(stats['p99_raw'])} | {kb(16 * stats['tiles'])} |")
            print(out[-1] + (f"   cut points paired: {paired:,} of {total:,}" if full else "   (sampled)"), flush=True)

            worst_fixture = (0.0, "-")
            worst_source = (0.0, "-")
            changes = []
            for position, ((title, lat, lng), facing) in enumerate(zip(region_spots, facings)):
                reference = references[position]
                expected = fixtures[position] if position < len(BEACHES) else reference
                if facing is None:
                    changes.append(f"{title}: outside coverage")
                    continue
                if facing.state != expected.state:
                    changes.append(f"{title}: {expected.state} → {facing.state}")
                if position < len(BEACHES) and facing.degrees is not None and expected.degrees is not None:
                    error = cf.angle_difference(facing.degrees, expected.degrees)
                    if error > worst_fixture[0]:
                        worst_fixture = (error, title)
                if facing.degrees is not None and reference.degrees is not None:
                    error = cf.angle_difference(facing.degrees, reference.degrees)
                    if error > worst_source[0]:
                        worst_source = (error, title)
            accuracy.append(
                f"| {region} | {tolerances[ti]:g} | 1e{len(str(scale)) - 1} | {1 / per_degree:g} "
                f"| {worst_fixture[0]:.1f}° ({worst_fixture[1]}) | {worst_source[0]:.1f}° ({worst_source[1]}) "
                f"| {'; '.join(changes) or 'none'} |")
            if per_degree == max(per_degrees) and scale == SCALES[0]:
                detail.append(f"**{region}, {tolerances[ti]:g} m**")
                detail.append("")
                for (title, _, _), facing in zip(region_spots, facings):
                    detail.append(f"- {title}: {describe(facing)}")
                detail.append("")
    build.close()

    out.append("")
    out.append("**Table 2: accuracy.** Worst error over the nine beaches against the Overpass captures, and over "
               "every spot against the full-detail source. A state change is a KNOWN, UNCERTAIN or UNKNOWN that "
               "differs from the capture (the nine) or from the full-detail source (the others).")
    out.append("")
    out.append("| Region | Tolerance (m) | Scale | Tile (°) | Worst against the captures | Worst against full detail "
               "| State changes |")
    out.append("|---|---|---|---|---|---|---|")
    out.extend(accuracy)
    out.append("")
    out.append("**Full-detail source at each spot** (the reference)")
    out.append("")
    for (title, lat, lng), reference in zip(spots, references):
        out.append(f"- {title} ({lat}, {lng}): {describe(reference)}")
    out.append("")
    out.append("**Overpass captures** (what the app works out today)")
    out.append("")
    for (title, _, _, _, _), fixture in zip(BEACHES, fixtures):
        out.append(f"- {title}: {describe(fixture)}")
    out.append("")
    out.append(f"**Per spot, through the asset** (tile {1 / max(per_degrees):g}°, 1e5)")
    out.append("")
    out.extend(detail)
    elapsed = time.time() - started
    memory = peak_memory_mb()
    out.append(f"Run time {elapsed / 60:.1f} min with {args.jobs} worker processes"
               + (f"; peak memory of the main process {memory:,.0f} MB." if memory else "."))
    report = "\n".join(out) + "\n"
    (CACHE / "measure-report.md").write_text(report, encoding="utf-8")
    print()
    print(report)
    print(f"Saved to {CACHE / 'measure-report.md'}")


def build_asset(args):
    check_port()
    started = time.time()
    per_degree = round(1 / args.tile_degrees)
    if per_degree not in TILES_PER_DEGREE:
        fail("--tile-degrees takes 1, 0.5 or 0.25")
    if args.scale not in SCALES:
        fail(f"--scale takes one of {SCALES}")
    region, boxes = region_boxes(args.region, args.bbox, per_degree)
    if len(boxes) > MAX_COVERAGE_BOXES:
        fail("too many coverage boxes")
    meta, shp_path, handle, shp = open_source(args)
    # An asset is about to be written: the source must still be the file whose hash was recorded
    if sha256_file(CACHE / SOURCE_NAME) != meta["sha256"]:
        fail(f"{SOURCE_NAME} has changed since it was downloaded; delete .cache/ and download again")
    spots = spots_for(["world"])
    watch, owners = watch_boxes([(lat, lng) for _, lat, lng in spots])
    build = Build(shp_path, shp, None if region == "world" else boxes, watch, [args.tolerance],
                  [(0, args.scale, per_degree)], args.jobs)
    near = watched_by_point(build.watched, owners, len(spots))
    references = [source_facing(shp, pieces, lat, lng) for (_, lat, lng), pieces in zip(spots, near)]
    check_orientation(references[:len(BEACHES)])
    head, blocks, stats = build.asset(0, region, boxes, source_date(meta))
    build.close()
    if stats["points"] < MIN_POINTS.get(region, 2):
        fail(f"only {stats['points']} points")
    output = Path(args.output)
    write_asset(output, head, blocks)
    with open(output, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        reader = Coastline(data)
        _, _, paired, total = verify_asset(reader, stats["ways"], stats["points"], build.cuts[0])
        print(f"Read back: {stats['ways']:,} ways, {stats['points']:,} points; cut points paired: {paired:,} of {total:,}")
        print()
        for (title, lat, lng), reference in zip(spots, references):
            facing = reader_facing(reader, lat, lng)
            print(f"  {title}: {describe(facing)}   [full detail: {describe(reference)}]")
        del reader
    memory = peak_memory_mb()
    print()
    print(f"Label: {stats['label']}")
    print(f"Source: {SOURCE_NAME}, dated {source_date(meta)}, SHA-256 {meta['sha256']}")
    print(f"Lines: {build.lines:,} source lines, {build.chains:,} after {build.joins:,} joins")
    print(f"Points: {stats['points']:,} in {stats['ways']:,} ways (source {build.source_points:,})")
    print(f"Tiles: {stats['tiles']:,}; header and directory {stats['head_bytes']:,} bytes; data {stats['data_bytes']:,} bytes")
    print(f"Largest tile: {stats['largest']:,} bytes deflated, {stats['largest_raw']:,} raw "
          f"(99%: {stats['p99']:,} and {stats['p99_raw']:,})")
    print(f"Wrote {output} ({stats['file_bytes']:,} bytes), SHA-256 {sha256_file(output)}")
    print(f"Run time {(time.time() - started) / 60:.1f} min" + (f"; peak memory {memory:,.0f} MB" if memory else ""))


def spot(args):
    """The full-detail facing at points: for choosing test spots"""
    meta, shp_path, handle, shp = open_source(args)
    points = []
    for text in args.points:
        try:
            latitude, longitude = (float(v) for v in text.split(","))
        except ValueError:
            fail(f"a point is LAT,LNG, got {text!r}")
        points.append((latitude, longitude))
    watch, owners = watch_boxes(points)
    _, _, watched, _ = scan(shp, [], watch)
    for (latitude, longitude), pieces in zip(points, watched_by_point(watched, owners, len(points))):
        print(f"{latitude}, {longitude}: {describe(source_facing(shp, pieces, latitude, longitude))}")


def decode(args):
    """Writes the lines of a box of a coastline file as GeoJSON"""
    try:
        south, west, north, east = (float(v) for v in args.bbox.split(","))
    except ValueError:
        fail("--bbox takes S,W,N,E")
    with open(args.file, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        reader = Coastline(data)
        print(f"Label: {reader.label}")
        features = []
        scale = reader.scale
        for index in range(len(reader.keys)):
            ylo, xlo = reader.tile_bounds(index)
            tile_south = ylo / scale - 90
            tile_west = xlo / scale - 180
            if (tile_south > north or tile_south + 1 / reader.per_degree < south
                    or tile_west > east or tile_west + 1 / reader.per_degree < west):
                continue
            for ys, xs in reader.tile(index):
                features.append({
                    "type": "Feature",
                    "properties": {"tile": reader.keys[index]},
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[(x - 180 * scale) / scale, (y - 90 * scale) / scale] for y, x in zip(ys, xs)],
                    },
                })
        del reader
    Path(args.geojson).write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
    print(f"Wrote {len(features)} lines to {args.geojson}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")   # the report has degree signs; a Windows pipe is not UTF-8
    if len(sys.argv) > 1 and sys.argv[1] == "decode":
        parser = argparse.ArgumentParser(prog="build_coastline.py decode", description=decode.__doc__)
        parser.add_argument("file", help="a coastline.nfcl file")
        parser.add_argument("--bbox", required=True, help="S,W,N,E in degrees; write --bbox=-34,151,-33,152")
        parser.add_argument("--geojson", required=True, help="the file to write")
        decode(parser.parse_args(sys.argv[2:]))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "spot":
        # Not argparse: it takes a point that starts with a minus sign for an option
        points = [a for a in sys.argv[2:] if not a.startswith("--")]
        if not points or any(a not in ("--offline", "--refresh") for a in sys.argv[2:] if a.startswith("--")):
            fail("usage: build_coastline.py spot LAT,LNG [LAT,LNG ...] [--offline] [--refresh]")
        spot(argparse.Namespace(points=points, offline="--offline" in sys.argv, refresh="--refresh" in sys.argv))
        return

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="never download; fail if the source is not cached")
    parser.add_argument("--refresh", action="store_true", help="download the source again")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="worker processes")
    # The defaults are the Australian file's: see "The Australian file" in README.md
    parser.add_argument("--region", choices=sorted(REGIONS), default="australia", help="the coverage preset")
    parser.add_argument("--bbox", action="append",
                        help="S,W,N,E: a coverage box instead of --region (repeatable). Write --bbox=-45,112,-9,155: "
                             "a value that starts with a minus sign needs the equals sign")
    parser.add_argument("--tolerance", type=float, default=0.0, help="Douglas-Peucker tolerance in metres; 0 keeps every point")
    parser.add_argument("--tile-degrees", type=float, default=0.25, help="tile size: 1, 0.5 or 0.25")
    parser.add_argument("--scale", type=int, default=SCALES[0], help="units per degree: 100000 or 1000000")
    parser.add_argument("--output", default=str(OUTPUT), help="the file to write")
    parser.add_argument("--measure", action="store_true", help="print size against accuracy; writes no asset")
    parser.add_argument("--regions", default="world,australia", help="--measure: regions, comma separated")
    parser.add_argument("--tolerances", default="0,5,10,20,40", help="--measure: tolerances in metres")
    parser.add_argument("--tile-degrees-list", dest="tile_degrees_measure", default="0.25,1",
                        help="--measure: tile sizes in degrees")
    parser.add_argument("--verify-all", action="store_true", help="--measure: read back every tile of world files too")
    parser.add_argument("--keep", action="store_true", help="--measure: keep the files under .cache/measure/")
    args = parser.parse_args()
    if args.measure:
        args.tile_degrees = args.tile_degrees_measure
        measure(args)
    else:
        build_asset(args)


if __name__ == "__main__":
    main()
