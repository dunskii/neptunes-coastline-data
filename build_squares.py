#!/usr/bin/env python3
"""Cuts the world's coastline into 2 degree squares, the files the app downloads (#140).

One run of build_coastline.py's world build (every point, 1e-5 degrees, 0.25 degree tiles) gives:

  <output>/site/<name>.nfcl      one file per 2 degree square that holds coastline, in the format
                                 of coastline.nfcl (README.md); named by its south-west corner,
                                 s10e114 for 10S..8S 114E..116E
  <output>/site/SHA256SUMS       their hashes, for `sha256sum -c`
  <output>/world.nfcl            the same tiles as one file: the whole Derivative Database (ODbL)
  <output>/coastline_squares.nfcm  the manifest the app ships: each square's size, SHA-256 and
                                 which of its tiles hold coastline, and each country's squares
  <output>/squares.json, report.md

`site/` is what is served (https://neptunesforecast.dunskii.com/coastline/<release>/); world.nfcl
goes to the public repo's release. --install also copies the manifest into the app's assets: do
that only for the run whose files are published, because the app checks every download against it.

Countries come from Natural Earth's 1:10m admin-0 countries (public domain): the squares a country's
outline passes through, with a margin. It is a list of what to download, never a statement about
borders.

Usage:
  python tools/coastline-data/build_squares.py --offline            # build and check, into .cache/squares/<release>/
  python tools/coastline-data/build_squares.py --offline --install  # and copy the manifest into the app
  python tools/coastline-data/build_squares.py --verify-dir DIR     # re-hash a folder of squares against the manifest

Standard library only. A world run takes about 4 minutes and 2 GB: close the emulator first.
"""

import argparse
import hashlib
import json
import math
import mmap
import os
import re
import shutil
import struct
import sys
import time
import urllib.request
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_coastline as bc  # noqa: E402  (this directory; the worker processes import it too)
import coast_facing as cf  # noqa: E402

SQUARE_DEGREES = 2
PER_DEGREE = 4                              # tiles per degree: the committed asset's 0.25 degree tiles
SCALE = bc.SCALES[0]                        # 1e5, the committed asset's
SIDE = SQUARE_DEGREES * PER_DEGREE          # tiles along a square's side
TILE_COLUMNS = 360 * PER_DEGREE
TILE_ROWS = 180 * PER_DEGREE
SQUARE_COLUMNS = 360 // SQUARE_DEGREES
SQUARE_ROWS = 180 // SQUARE_DEGREES

MANIFEST_MAGIC = b"NFCM"
MANIFEST_VERSION = 1
MANIFEST_NAME = "coastline_squares.nfcm"
APP_MANIFEST = (bc._APP_ASSETS if bc._APP_ASSETS.is_dir() else HERE) / MANIFEST_NAME
RELEASE_ID = re.compile(r"[a-z0-9.-]{1,64}")   # it becomes a URL part and a folder name
MAX_SQUARES = SQUARE_ROWS * SQUARE_COLUMNS
MAX_COUNTRIES = 1_000

# Fewer squares than this means a broken build (2026-11-20's source has 2,882)
MIN_SQUARES = 2_500
# A spot through the squares against the full-detail source, in degrees. The squares hold every
# point, so the difference is only the 1e-5 rounding (Noosa: 0.5)
SPOT_GATE_DEGREES = 1.0

NE_NAME = "ne_10m_admin_0_countries.geojson"
NE_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/" + NE_NAME
NE_SHA256 = "239eec57ac17f100a11e2536cffc56752c318b50ae765b0918ff7aab4ce8f255"
MAX_NE_BYTES = 64 << 20
# A country's outline is widened by this many 0.25 degree tiles: Natural Earth leaves out reefs and
# small islands, and its coast is drawn more coarsely than OpenStreetMap's
COUNTRY_MARGIN_TILES = 2
OUTLINE_STEP_DEGREES = 0.05                 # an outline's long segments are walked in steps of this
# Natural Earth rows without an ISO code whose coast belongs in a neighbour's download, by ADM0_A3.
# The other rows without a code have no coast or are reefs no country's list needs
FOLDED = {"SOL": "SO", "CYN": "CY", "CNM": "CY", "ESB": "CY", "WSB": "CY", "USG": "CU"}


# ---------------------------------------------------------------------------------------------
# The square grid. CoastlineSquareGrid.kt does the same in the app.
# ---------------------------------------------------------------------------------------------

def square_key(tile_key):
    """The square a 0.25 degree tile belongs to: row * 180 + column, from the south-west"""
    row, column = divmod(tile_key, TILE_COLUMNS)
    return (row // SIDE) * SQUARE_COLUMNS + column // SIDE


def mask_bit(tile_key):
    """The tile's bit in its square's mask: rows from the south, columns from the west"""
    row, column = divmod(tile_key, TILE_COLUMNS)
    return (row % SIDE) * SIDE + column % SIDE


def square_box(key):
    """(south, west, north, east) in whole degrees"""
    row, column = divmod(key, SQUARE_COLUMNS)
    south = row * SQUARE_DEGREES - 90
    west = column * SQUARE_DEGREES - 180
    return south, west, south + SQUARE_DEGREES, west + SQUARE_DEGREES


def square_name(key):
    """The south-west corner: s10e114 for 10S..8S 114E..116E"""
    south, west, _, _ = square_box(key)
    return f"{'s' if south < 0 else 'n'}{abs(south):02d}{'w' if west < 0 else 'e'}{abs(west):03d}"


def tile_keys_near(latitude, longitude, reach=bc.REACH_METRES):
    """Every tile key the reach box of a point touches (Coastline.tiles_near without a directory)"""
    d_lat = reach / cf.METRES_PER_DEGREE_LAT
    south = max(-90.0, latitude - d_lat)
    north = min(90.0, latitude + d_lat)
    cosine = math.cos(math.radians(latitude))
    if cosine < 0.01:
        spans = [(-180.0, 180.0)]
    else:
        d_lng = reach / (cf.METRES_PER_DEGREE_LNG * cosine)
        west = longitude - d_lng
        east = longitude + d_lng
        if west < -180.0:
            spans = [(west + 360.0, 180.0), (-180.0, east)]
        elif east > 180.0:
            spans = [(west, 180.0), (-180.0, east - 360.0)]
        else:
            spans = [(west, east)]
    first_row = min(TILE_ROWS - 1, int((south + 90) * PER_DEGREE))
    last_row = min(TILE_ROWS - 1, int((north + 90) * PER_DEGREE))
    keys = []
    for west, east in spans:
        first_column = min(TILE_COLUMNS - 1, int((west + 180) * PER_DEGREE))
        last_column = min(TILE_COLUMNS - 1, int((east + 180) * PER_DEGREE))
        for row in range(first_row, last_row + 1):
            for column in range(first_column, last_column + 1):
                key = row * TILE_COLUMNS + column
                if key not in keys:
                    keys.append(key)
    return sorted(keys)


# ---------------------------------------------------------------------------------------------
# The manifest. CoastlineManifest.kt reads it in the app. Big-endian, like the coastline file.
# ---------------------------------------------------------------------------------------------

def manifest_bytes(release, label, squares, countries):
    """squares: [(key, mask, size, sha256 bytes)] by ascending key. countries: [(code, name, [square keys])] by code."""
    release_bytes = release.encode("ascii")
    label_bytes = label.encode("utf-8")
    out = bytearray()
    out += MANIFEST_MAGIC
    out += struct.pack(">H", MANIFEST_VERSION)
    out += struct.pack(">H", len(release_bytes)) + release_bytes
    out += struct.pack(">H", len(label_bytes)) + label_bytes
    out += struct.pack(">IBB", SCALE, PER_DEGREE, SQUARE_DEGREES)
    out += struct.pack(">I", len(squares))
    for key, mask, size, digest in squares:
        out += struct.pack(">HQI", key, mask, size) + digest
    out += struct.pack(">H", len(countries))
    for code, name, keys in countries:
        name_bytes = name.encode("utf-8")
        out += code.encode("ascii") + struct.pack(">B", len(name_bytes)) + name_bytes
        out += struct.pack(">H", len(keys)) + struct.pack(f">{len(keys)}H", *keys)
    return bytes(out)


def read_manifest(data):
    """{release, label, squares: {key: (mask, size, sha256)}, countries: [(code, name, [keys])]}, checked as the app checks it"""
    size = len(data)
    pos = 0

    def take(count):
        nonlocal pos
        if count < 0 or pos + count > size:
            raise ValueError("the manifest ends early")
        pos += count
        return data[pos - count:pos]

    if take(4) != MANIFEST_MAGIC:
        raise ValueError("not a coastline manifest")
    (version,) = struct.unpack(">H", take(2))
    if version != MANIFEST_VERSION:
        raise ValueError(f"unsupported manifest version {version}")
    release = take(struct.unpack(">H", take(2))[0]).decode("ascii")
    if not RELEASE_ID.fullmatch(release):
        raise ValueError("a release id the app would refuse")
    label = take(struct.unpack(">H", take(2))[0]).decode("utf-8")
    scale, per_degree, degrees = struct.unpack(">IBB", take(6))
    if (scale, per_degree, degrees) != (SCALE, PER_DEGREE, SQUARE_DEGREES):
        raise ValueError("a grid this tool does not write")
    (count,) = struct.unpack(">I", take(4))
    if not 1 <= count <= MAX_SQUARES:
        raise ValueError("bad square count")
    squares = {}
    last = -1
    for _ in range(count):
        key, mask, file_size = struct.unpack(">HQI", take(14))
        digest = bytes(take(32))
        if key <= last or key >= MAX_SQUARES or not mask or not file_size:
            raise ValueError("a bad square entry")
        last = key
        squares[key] = (mask, file_size, digest)
    (country_count,) = struct.unpack(">H", take(2))
    if country_count > MAX_COUNTRIES:
        raise ValueError("bad country count")
    countries = []
    last_code = ""
    for _ in range(country_count):
        code = take(2).decode("ascii")
        name = take(struct.unpack(">B", take(1))[0]).decode("utf-8")
        (key_count,) = struct.unpack(">H", take(2))
        keys = list(struct.unpack(f">{key_count}H", take(2 * key_count)))
        if not re.fullmatch(r"[A-Z]{2}", code) or code <= last_code or not name or not keys:
            raise ValueError("a bad country entry")
        if any(b <= a for a, b in zip(keys, keys[1:])) or any(k not in squares for k in keys):
            raise ValueError("a country's squares are not ascending squares of this manifest")
        last_code = code
        countries.append((code, name, keys))
    if pos != size:
        raise ValueError("the manifest does not end after the last country")
    return {"release": release, "label": label, "squares": squares, "countries": countries}


# ---------------------------------------------------------------------------------------------
# Reading through the squares, as the app will (LocalCoastlineLookup): tile by tile
# ---------------------------------------------------------------------------------------------

class SquareSet:
    """A folder of squares read as one coastline.

    Each tile a lookup touches comes from its square. A tile whose mask bit is clear holds no
    coastline. A square that should be there and is not makes the lookup unanswerable.
    """

    def __init__(self, folder, manifest):
        self.folder = Path(folder)
        self.squares = manifest["squares"]
        self.readers = {}

    def reader(self, square):
        if square not in self.readers:
            path = self.folder / f"{square_name(square)}.nfcl"
            self.readers[square] = bc.Coastline(path.read_bytes()) if path.is_file() else None
        return self.readers[square]

    def sources(self, latitude, longitude, reach=bc.REACH_METRES):
        """[(tile key, square key)] for the tiles in reach that hold coastline"""
        found = []
        for key in tile_keys_near(latitude, longitude, reach):
            square = square_key(key)
            entry = self.squares.get(square)
            if entry is not None and entry[0] >> mask_bit(key) & 1:
                found.append((key, square))
        return found

    def squares_needed(self, latitude, longitude, reach=bc.REACH_METRES):
        return sorted({square for _, square in self.sources(latitude, longitude, reach)})

    def ways_near(self, latitude, longitude, reach=bc.REACH_METRES):
        """The ways within reach as [(lat, lng)]; None when a square it needs is not in the folder"""
        ways = []
        for key, square in self.sources(latitude, longitude, reach):
            reader = self.reader(square)
            if reader is None:
                return None
            index = reader.index_of.get(key)
            if index is None:
                raise ValueError(f"{square_name(square)}: the manifest's mask names a tile the file lacks")
            for ys, xs in reader.tile(index):
                ways.append([((y - 90 * SCALE) / SCALE, (x - 180 * SCALE) / SCALE) for y, x in zip(ys, xs)])
        return bc.crop(ways, latitude, longitude, reach)


def set_facing(squares, latitude, longitude):
    ways = squares.ways_near(latitude, longitude)
    return None if ways is None else cf.coast_facing(latitude, longitude, ways)


# ---------------------------------------------------------------------------------------------
# Countries
# ---------------------------------------------------------------------------------------------

def fetch_countries(offline):
    """Natural Earth's countries, cached and pinned by hash"""
    path = bc.CACHE / NE_NAME
    if not path.is_file():
        if offline:
            bc.fail(f"{NE_NAME} is not in .cache/ (run once without --offline)")
        print(f"Downloading {NE_URL}")
        bc.CACHE.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(NE_URL, headers={"User-Agent": bc.USER_AGENT})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read(MAX_NE_BYTES + 1)
        if len(data) > MAX_NE_BYTES:
            bc.fail(f"{NE_NAME} is larger than expected")
        temporary = path.with_suffix(".part")
        temporary.write_bytes(data)
        os.replace(temporary, path)
    if bc.sha256_file(path) != NE_SHA256:
        bc.fail(f"{path} is not the pinned Natural Earth file; delete it, or update NE_URL and NE_SHA256 together")
    return json.loads(path.read_text(encoding="utf-8"))["features"]


def outline_tiles(geometry):
    """The 0.25 degree tiles (row, column) a country's rings pass through"""
    if geometry["type"] == "Polygon":
        polygons = [geometry["coordinates"]]
    elif geometry["type"] == "MultiPolygon":
        polygons = geometry["coordinates"]
    else:
        return set()
    marked = set()
    for polygon in polygons:
        for ring in polygon:
            for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
                steps = max(1, int(max(abs(x2 - x1), abs(y2 - y1)) / OUTLINE_STEP_DEGREES))
                for i in range(steps + 1):
                    x = x1 + (x2 - x1) * i / steps
                    y = y1 + (y2 - y1) * i / steps
                    marked.add((min(TILE_ROWS - 1, max(0, int((y + 90) * PER_DEGREE))),
                                min(TILE_COLUMNS - 1, max(0, int((x + 180) * PER_DEGREE)))))
    return marked


def country_outlines(features):
    """({code: (name, outline tiles)}, [rows left out]) with rows of one code merged"""
    outlines = {}
    left_out = []
    for feature in features:
        properties = feature["properties"]
        code = properties.get("ISO_A2_EH")
        own = bool(code) and re.fullmatch(r"[A-Z]{2}", code) is not None
        if not own:
            code = FOLDED.get(properties.get("ADM0_A3"))
        if code is None:
            left_out.append(properties.get("ADMIN", "?"))
            continue
        tiles = outline_tiles(feature["geometry"])
        name, merged, primary = outlines.get(code, (None, set(), False))
        merged |= tiles
        # The row that names the code: a country itself, before its territories and anything folded in
        is_country = own and properties.get("TYPE") in ("Sovereign country", "Country")
        if name is None or (is_country and not primary):
            name = properties.get("NAME_LONG") or properties.get("ADMIN")
            primary = is_country
        outlines[code] = (name, merged, primary)
    return {code: (name, tiles) for code, (name, tiles, _) in outlines.items()}, left_out


def widen(tiles, margin, coast):
    """The coastline tile keys within [margin] tiles of an outline"""
    found = set()
    for row, column in tiles:
        for d_row in range(-margin, margin + 1):
            r = row + d_row
            if not 0 <= r < TILE_ROWS:
                continue
            for d_column in range(-margin, margin + 1):
                key = r * TILE_COLUMNS + (column + d_column) % TILE_COLUMNS
                if key in coast:
                    found.add(key)
    return found


# ---------------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------------

def verify_folder(folder, manifest):
    """Every square of the manifest is in the folder with its size and hash, and nothing else is. Returns problems."""
    folder = Path(folder)
    problems = []
    expected = {f"{square_name(key)}.nfcl": entry for key, entry in manifest["squares"].items()}
    present = {path.name for path in folder.glob("*.nfcl")}
    for name in sorted(present - set(expected)):
        problems.append(f"{name}: not in the manifest")
    for name, (_, size, digest) in sorted(expected.items()):
        path = folder / name
        if name not in present:
            problems.append(f"{name}: missing")
        elif path.stat().st_size != size:
            problems.append(f"{name}: {path.stat().st_size} bytes, the manifest says {size}")
        elif hashlib.sha256(path.read_bytes()).digest() != digest:
            problems.append(f"{name}: SHA-256 differs from the manifest")
    return problems


def percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def size_text(value):
    return f"{value / 1e6:.1f} MB" if value >= 1e6 else f"{value / 1e3:,.0f} KB"


# ---------------------------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------------------------

def build(args):
    bc.check_port()
    started = time.time()
    meta, shp_path, handle, shp = bc.open_source(args)
    if bc.sha256_file(bc.CACHE / bc.SOURCE_NAME) != meta["sha256"]:
        bc.fail(f"{bc.SOURCE_NAME} has changed since it was downloaded; delete .cache/ and download again")
    date = bc.source_date(meta)
    release = args.release or f"{date}-squares-0m"
    if not RELEASE_ID.fullmatch(release):
        bc.fail(f"--release takes lower-case letters, digits, dots and hyphens, at most 64: {release!r}")
    features = None if args.no_countries else fetch_countries(args.offline)
    out = Path(args.output_dir) if args.output_dir else bc.CACHE / "squares" / release
    site = out / "site"

    spots = bc.spots_for(["world"])
    watch, owners = bc.watch_boxes([(lat, lng) for _, lat, lng in spots])
    world_build = bc.Build(shp_path, shp, None, watch, [0.0], [(0, SCALE, PER_DEGREE)], args.jobs)
    near = bc.watched_by_point(world_build.watched, owners, len(spots))
    references = [bc.source_facing(shp, pieces, lat, lng) for (_, lat, lng), pieces in zip(spots, near)]
    bc.check_orientation(references[:len(bc.BEACHES)])
    head, blocks, stats = world_build.asset(0, "world", bc.REGIONS["world"], date)
    world_build.close()
    if stats["points"] < bc.MIN_POINTS["world"]:
        bc.fail(f"only {stats['points']} points")
    store = world_build.compressed[0]
    keys = sorted(world_build.tiles[0])
    if len(keys) != stats["tiles"]:
        bc.fail("the world file does not hold every tile")

    # Write: the world, then each square from the same deflated tiles
    if site.is_dir():
        shutil.rmtree(site)
    site.mkdir(parents=True)
    world_path = out / "world.nfcl"
    bc.write_asset(world_path, head, blocks)
    groups = {}
    for key in keys:
        groups.setdefault(square_key(key), []).append(key)
    if len(groups) < MIN_SQUARES:
        bc.fail(f"only {len(groups)} squares")
    entries = []
    for square in sorted(groups):
        name = square_name(square)
        label = f"osmdata coastlines-split-4326 {date}; douglas-peucker 0 m; 1e5; square {name}; tiles 0.25 deg"
        tiles = [(key, store[key][0], store[key][1]) for key in groups[square]]
        square_head, square_blocks = bc.asset_bytes(label, SCALE, PER_DEGREE, [square_box(square)], tiles)
        data = square_head + b"".join(square_blocks)
        (site / f"{name}.nfcl").write_bytes(data)
        mask = 0
        for key in groups[square]:
            mask |= 1 << mask_bit(key)
        entries.append((square, mask, len(data), hashlib.sha256(data).digest()))
    sums = "".join(f"{digest.hex()}  {square_name(square)}.nfcl\n" for square, _, _, digest in entries)
    (site / "SHA256SUMS").write_bytes(sums.encode("ascii"))

    report = []

    def say(line=""):
        print(line, flush=True)
        report.append(line)

    # Countries
    countries = []
    country_rows = []
    orphan_lines = []
    if features is not None:
        coast = set(keys)
        outlines, left_out = country_outlines(features)
        sizes = {square: size for square, _, size, _ in entries}
        claimed = set()
        for code in sorted(outlines):
            name, tiles = outlines[code]
            own = widen(tiles, COUNTRY_MARGIN_TILES, coast)
            if not own:
                continue
            claimed |= own
            square_keys = sorted({square_key(key) for key in own})
            countries.append((code, name, square_keys))
            country_rows.append((sum(sizes[s] for s in square_keys), code, name, len(square_keys)))
        tile_bytes = {key: len(store[key][0]) for key in keys}
        total_bytes = sum(tile_bytes.values())
        for margin in range(0, 5):
            taken = set()
            for name, tiles in outlines.values():
                taken |= widen(tiles, margin, coast)
            orphans = coast - taken
            orphan_lines.append(f"  margin {margin} tiles: {len(orphans):,} coastline tiles in no country's list "
                                f"({sum(tile_bytes[k] for k in orphans) / total_bytes:.1%} of the data)"
                                + ("   <- used" if margin == COUNTRY_MARGIN_TILES else ""))
        orphan_squares = set(groups) - {s for _, _, square_keys in countries for s in square_keys}
        orphan_lines.append(f"  squares in no country's list at margin {COUNTRY_MARGIN_TILES}: {len(orphan_squares):,} of {len(groups):,} "
                            f"({size_text(sum(sizes[s] for s in orphan_squares))}); the automatic download and Whole world still reach them")
        orphan_lines.append("  Natural Earth rows left out (no code, no neighbour to fold into): " + ", ".join(sorted(left_out)))

    label = f"osmdata coastlines-split-4326 {date}; douglas-peucker 0 m; 1e5; squares {SQUARE_DEGREES} deg; tiles 0.25 deg"
    manifest_data = manifest_bytes(release, label, entries, countries)
    manifest_path = out / MANIFEST_NAME
    manifest_path.write_bytes(manifest_data)

    # Checks. The world file is decoded in full (counts, cut points); a square then only has to
    # hold the world's own blocks
    with open(world_path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        world = bc.Coastline(data)
        _, _, paired, total = bc.verify_asset(world, stats["ways"], stats["points"], world_build.cuts[0])
        say(f"World read back: {stats['ways']:,} ways, {stats['points']:,} points; cut points paired: {paired:,} of {total:,}")

        manifest = read_manifest(manifest_data)
        if (manifest["release"], manifest["label"]) != (release, label) or manifest["countries"] != countries \
                or manifest["squares"] != {square: (mask, size, digest) for square, mask, size, digest in entries}:
            bc.fail("the manifest does not read back as written")
        problems = verify_folder(site, manifest)
        if problems:
            bc.fail("the squares do not match the manifest: " + "; ".join(problems[:5]))
        if (site / "SHA256SUMS").read_bytes().decode("ascii") != sums:
            bc.fail("SHA256SUMS does not read back")
        tiles_seen = 0
        for square, mask, size, _ in entries:
            reader = bc.Coastline((site / f"{square_name(square)}.nfcl").read_bytes())
            if reader.boxes != [tuple(v * SCALE for v in square_box(square))]:
                bc.fail(f"{square_name(square)}: its coverage is not its square")
            if reader.keys != groups[square] or (reader.scale, reader.per_degree) != (SCALE, PER_DEGREE):
                bc.fail(f"{square_name(square)}: its tiles are not its square's")
            if len(reader.label.encode("utf-8")) > 1_000 or reader.directory_bytes > 2 << 20:
                bc.fail(f"{square_name(square)}: over the app's limits")
            read_mask = 0
            for index, key in enumerate(reader.keys):
                if square_key(key) != square:
                    bc.fail(f"{square_name(square)}: holds a tile of another square")
                read_mask |= 1 << mask_bit(key)
                offset = reader.offsets[index]
                if bytes(reader.data[offset:offset + reader.lengths[index]]) != store[key][0] \
                        or reader.raw_lengths[index] != store[key][1]:
                    bc.fail(f"{square_name(square)}: a tile is not the world's")
            if read_mask != mask:
                bc.fail(f"{square_name(square)}: the mask does not name its tiles")
            tiles_seen += len(reader.keys)
        if tiles_seen != len(keys):
            bc.fail(f"the squares hold {tiles_seen} tiles, the world {len(keys)}")
        say(f"Squares read back: {len(entries):,} files hold the world's {tiles_seen:,} tiles, each tile in one square")
        del world

    say()
    say("Spots through the squares, against the full-detail source:")
    squares = SquareSet(site, manifest)
    for (title, lat, lng), reference in zip(spots, references):
        facing = set_facing(squares, lat, lng)
        needed = squares.squares_needed(lat, lng)
        source = ", ".join(square_name(s) for s in needed) if needed else "no coastline in reach"
        say(f"  {title}: {bc.describe(facing)}   [{source}]")
        if facing is None or facing.state != reference.state:
            bc.fail(f"{title}: {bc.describe(facing)} through the squares, {bc.describe(reference)} in full detail")
        if facing.degrees is not None and cf.angle_difference(facing.degrees, reference.degrees) > SPOT_GATE_DEGREES:
            bc.fail(f"{title}: {facing.degrees:.1f} through the squares, {reference.degrees:.1f} in full detail")

    # Report
    file_sizes = [size for _, _, size, _ in entries]
    largest = max(entries, key=lambda entry: entry[2])
    bali = next((size for square, _, size, _ in entries if square_name(square) == "s10e114"), None)
    say()
    say(f"Release: {release}")
    say(f"Source: {bc.SOURCE_NAME}, dated {date}, SHA-256 {meta['sha256']}")
    say(f"World: {stats['tiles']:,} tiles, {stats['points']:,} points, {stats['file_bytes']:,} bytes, SHA-256 {bc.sha256_file(world_path)}")
    say(f"Squares: {len(entries):,} files, {sum(file_sizes):,} bytes; median {size_text(percentile(file_sizes, 0.5))}, "
        f"90% {size_text(percentile(file_sizes, 0.9))}, 99% {size_text(percentile(file_sizes, 0.99))}, "
        f"largest {size_text(largest[2])} ({square_name(largest[0])})")
    if bali is not None:
        say(f"Bali (s10e114): {bali:,} bytes")
    say(f"SHA256SUMS: SHA-256 {bc.sha256_file(site / 'SHA256SUMS')}")
    say(f"Manifest: {len(manifest_data):,} bytes, {len(countries)} countries, SHA-256 {hashlib.sha256(manifest_data).hexdigest()}")
    if country_rows:
        country_sizes = [row[0] for row in country_rows]
        say(f"Countries: median {size_text(percentile(country_sizes, 0.5))}, 90% {size_text(percentile(country_sizes, 0.9))}; "
            f"margin {COUNTRY_MARGIN_TILES} tiles; Natural Earth {NE_NAME}, SHA-256 {NE_SHA256}")
        for line in orphan_lines:
            say(line)
        say()
        say("| Country | Squares | Download |")
        say("|---|---|---|")
        for size, code, name, count in sorted(country_rows, reverse=True):
            say(f"| {name} ({code}) | {count} | {size_text(size)} |")
    say()
    say(f"Python {sys.version.split()[0]}, zlib {zlib.ZLIB_RUNTIME_VERSION}")
    memory = bc.peak_memory_mb()
    say(f"Run time {(time.time() - started) / 60:.1f} min" + (f"; peak memory {memory:,.0f} MB" if memory else ""))

    (out / "squares.json").write_text(json.dumps({
        "release": release, "label": label, "source_date": date, "source_sha256": meta["sha256"],
        "squares": len(entries), "square_bytes": sum(file_sizes), "world_bytes": stats["file_bytes"],
        "world_sha256": bc.sha256_file(world_path), "sha256sums_sha256": bc.sha256_file(site / "SHA256SUMS"),
        "manifest_sha256": hashlib.sha256(manifest_data).hexdigest(), "countries": len(countries),
        "python": sys.version.split()[0], "zlib": zlib.ZLIB_RUNTIME_VERSION,
    }, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text("\n".join(report) + "\n", encoding="utf-8")

    if args.install:
        APP_MANIFEST.write_bytes(manifest_data)
        print(f"Wrote {APP_MANIFEST}: publish {site} and {world_path} before a build ships it")
    print(f"Wrote {out}")


def verify_dir(args):
    manifest_path = Path(args.manifest) if args.manifest else APP_MANIFEST
    if not manifest_path.is_file():
        bc.fail(f"no manifest at {manifest_path} (--manifest FILE)")
    manifest = read_manifest(manifest_path.read_bytes())
    problems = verify_folder(args.verify_dir, manifest)
    for problem in problems[:50]:
        print(problem)
    if problems:
        bc.fail(f"{len(problems)} problems against {manifest_path.name} ({manifest['release']})")
    print(f"{len(manifest['squares']):,} squares match {manifest_path.name} ({manifest['release']})")


def main():
    # A country's name may not fit the console's encoding (Windows): never fail on a print
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="never download; fail if a source is not cached")
    parser.add_argument("--refresh", action="store_true", help="download the coastline source again")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="worker processes")
    parser.add_argument("--release", help="the release id (default: <source date>-squares-0m)")
    parser.add_argument("--output-dir", help="where to write (default: .cache/squares/<release>/)")
    parser.add_argument("--no-countries", action="store_true", help="leave the country lists out of the manifest")
    parser.add_argument("--install", action="store_true", help="also copy the manifest into the app's assets")
    parser.add_argument("--verify-dir", help="only re-hash this folder of squares against the manifest")
    parser.add_argument("--manifest", help="--verify-dir: the manifest to check against (default: the app's)")
    args = parser.parse_args()
    if args.verify_dir:
        verify_dir(args)
    else:
        build(args)


if __name__ == "__main__":
    main()
