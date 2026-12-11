# Neptune's Forecast coastline data

A compact, tiled copy of OpenStreetMap's coastline, and the tool that builds it. The Android app
Neptune's Forecast downloads it in small squares ("Squares" below) and uses it, on the phone, to
work out which way the coast faces at a saved location: whether the wind is offshore or onshore,
and how the swell reaches the beach.

This repository exists so that the database is available to everyone, as its licence asks.

## The app's signing certificate

Every Neptune's Forecast app file, from [the website](https://neptunesforecast.dunskii.com/download)
and later from Google Play, is signed with one key. The SHA-256 of its certificate is:

```
3e1aa0f3d18e18bf6aec7356a4f56acf344a1d919e983f1a09463aaa57da2f95
```

It is written here as well as on the website's Download page, so that a page changed on its way to
you cannot change both. To check a downloaded file, run
`apksigner verify --print-certs neptunes-forecast-<version>.apk` (Android SDK build-tools) and
compare the "certificate SHA-256 digest" line. Android itself refuses an update signed by any
other key.

## Licence

- **The data** (`world.nfcl` and `coastline.nfcl`, attached to the releases, the squares cut from
  `world.nfcl`, and the captures in `fixtures/`) is a Derivative Database of [OpenStreetMap](https://www.openstreetmap.org/copyright) coastline.
  © OpenStreetMap contributors. It is made available under the
  [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See
  [DATA_LICENSE.md](DATA_LICENSE.md).
- **The scripts** (`build_coastline.py`, `build_squares.py`, `coast_facing.py`) are under the MIT licence. See
  [LICENSE](LICENSE).

The source is the coastline file of [osmdata.openstreetmap.de](https://osmdata.openstreetmap.de/data/coastlines.html)
(`coastlines-split-4326`, built by OSMCoastline from OSM's `natural=coastline` ways).

## Releases

### `2026-11-20-squares-0m`: the world, current

- What the app downloads, as squares ("Squares" below). Attached: `world.nfcl`, the whole
  database in one file, and `SHA256SUMS`, the hash of every square.
- Label inside the files: `osmdata coastlines-split-4326 2026-11-20; douglas-peucker 0 m; 1e5; squares 2 deg; tiles 0.25 deg`
- Coverage: every coastline in the source. Not simplified: every source point, rounded to 1e-5
  degrees (about 1.1 m).
- 39,339 tiles of 0.25 degrees, 957,842 ways, 79,154,544 points, 133,222,517 bytes; as squares,
  2,882 files, 133,711,169 bytes.
- SHA-256 of `world.nfcl`: `9f04dc59c60886af8e1d098588dcc89ae9ba9c9b824432012faf3aee48e8e271`
- SHA-256 of `SHA256SUMS`: `1c6dc9171693cea118d426792ae9b5133bdfdb9a170a0f6a698d7c1a09b4be5a`
- SHA-256 of the source zip (dated 2026-11-20): `03907819bde6a36d6f949f51270704b81bb4d0fc5f8e776dccd910d540d61c65`
- Built with Python 3.13.7 and zlib 1.3.1. Another zlib can compress to different bytes with the
  same contents.

### `2026-11-20-australia-0m`: Australia, earlier

- The Australian file the app shipped until it moved to the squares. Attached: `coastline.nfcl`.
- Label inside the file: `osmdata coastlines-split-4326 2026-11-20; douglas-peucker 0 m; 1e5; australia; tiles 0.25 deg`
- Coverage: Australia (the mainland, Tasmania, the Torres Strait and the Great Barrier Reef in one
  box, and boxes for Lord Howe, Norfolk, Christmas and the Cocos (Keeling) Islands).
- Not simplified: every source point, rounded to 1e-5 degrees (about 1.1 m).
- 1,576 tiles of 0.25 degrees, 15,253 ways, 1,996,207 points, 3,618,335 bytes.
- SHA-256 of `coastline.nfcl`: `996fff1b7e30bda060985cfb4f8278205f354b993a90c17cd3a15be746dcbceb`
- SHA-256 of the source zip (dated 2026-11-20): `03907819bde6a36d6f949f51270704b81bb4d0fc5f8e776dccd910d540d61c65`

## Squares: the coastline the app downloads

The app ships no coastline of its own: it downloads the coastline around each saved location, or
a whole country, in 2 degree squares.

- `world.nfcl`, attached to release `2026-11-20-squares-0m`, is the whole world in one file (the same format, every
  point): 39,339 tiles, 79,154,544 points, 133,222,517 bytes.
- The squares are the same tiles cut into one file per 2 degree square that holds coastline
  (2,882 files, named by their south-west corner: `s10e114` is 10S..8S 114E..116E). The app
  fetches them from `https://neptunesforecast.dunskii.com/coastline/<release>/<name>.nfcl`.
  `SHA256SUMS`, attached to the same release, lists the hash of every square.
- `build_squares.py` writes all of it, and the manifest the app checks each download against
  (its format is in the script's own comments).
- To check a square: `sha256sum -c SHA256SUMS` in a folder that holds it. To cut the squares
  yourself: `python build_squares.py --no-countries`, which also needs `coast_facing.py` and
  `fixtures/`.
- Each country's list of squares comes from [Natural Earth](https://www.naturalearthdata.com/)
  (public domain). It is a list of what to download, never a statement about borders.

## Using the file without the app

```bash
python build_coastline.py decode coastline.nfcl --bbox=-34,151,-33,152 --geojson sydney.json
```

writes the coastline lines of a box as GeoJSON. Ways are in OSM's order: land on the left, sea on
the right. The format is below; the reader is the `Coastline` class in `build_coastline.py`.

## Rebuilding it

Python 3, standard library only.

```bash
python build_coastline.py                 # the Australian release's file, into .cache/coastline.nfcl
python build_squares.py --no-countries    # the world: world.nfcl, the squares and SHA256SUMS, into .cache/squares/
python build_coastline.py --measure       # size against accuracy for the world and Australia; writes no file
python build_coastline.py --region world --tolerance 10 --tile-degrees 1 --output world.nfcl
python build_coastline.py spot -33.8915,151.2767    # which way the full-detail coast faces at a point
```

The first run downloads the 927 MB source into `.cache/` and copies its `lines.shp` out (1.3 GB).
`--offline` never downloads; `--refresh` downloads again. A value that starts with a minus sign
needs an equals sign: `--bbox=-45,112,-9,155`. A world run takes about 7 minutes with 7 worker
processes and about 2.5 GB of memory in the main process; Australia alone takes under a minute.

A rebuild from the same source file gives the same bytes. OpenStreetMap changes daily, so a
rebuild from a newer download differs.

The source draws its lines with the land on the **right**, the reverse of OSM's own ways. The tool
turns each line round as it reads it, so the file has land on the left.

## Format (version 1, big-endian)

| Field | Type |
|---|---|
| magic | `NFCL` (4 bytes) |
| format version | u16 = 1 |
| label | u16 length, then UTF-8 |
| scale | u32, units per degree: 100000 or 1000000 |
| tiles per degree | u8: 1, 2 or 4 |
| coverage count | u8, 1 to 255 |
| coverage boxes | for each: i32 south, west, north, east, in degrees x scale, on tile edges |
| tile count | u32, at least 1 |
| directory length | u32, the bytes of the next block |
| directory | one zlib block. Inflated: keys i32 x count (strictly ascending), deflated lengths i32 x count, raw lengths i32 x count |
| tile data | each tile's zlib block, back to back in key order. Nothing follows the last one |

- A tile's key is `row * (360 * tilesPerDegree) + column`, with `row = floor((lat + 90) * tilesPerDegree)`
  and `column = floor((lng + 180) * tilesPerDegree)`. Only tiles with coastline are stored.
- A tile, inflated: the way count (varint, at least 1), then for each way its point count (varint,
  at least 2), the first point as two varints (latitude then longitude, in units north and east
  of the tile's south-west corner), then for each further point two zig-zag varints (the step in
  latitude, then longitude). Varints are unsigned LEB128.
- Every point lies inside its tile, edges included. Ways are in OSM's order: land on the left.
- zlib, not raw deflate, so each block carries a checksum (Adler-32) that the reader verifies.

### How lines are cut

- Source pieces that end where another starts are joined first, so no point is kept only because
  the source was cut there.
- Each line is simplified with Douglas-Peucker in metres (tolerance 0 keeps everything), rounded
  to the scale, and consecutive equal points are dropped.
- Where a line crosses a tile edge a **cut point** is added: exact on the edge crossed, the other
  coordinate rounded. It ends one piece and starts the next, so both tiles hold the identical
  point, and `coastFacing()` joins them again (it joins ways whose end points are equal). Lines
  that meet at 180 degrees have different end points (180 and -180), as in OSM, and do not join.
- Tiles outside the coverage boxes are dropped. The reader answers "no data" (the app: facing
  unknown) for a point whose reach of 1.5 km is not wholly inside one box.

## What the tool checks (a failure stops it)

- **The port:** `coast_facing.py` on the nine Overpass captures of
  `fixtures/` gives the app's facings.
- **Orientation:** the source lines at the nine beaches face within 90 degrees of the captures.
- **Round trip:** each worker reads back every way it writes; the finished file is then read in
  full (a regional build) and its way and point counts compared.
- **Cut points:** every cut point inside the coverage ends one piece and starts another
  (`cut points paired: 4,002 of 4,002` for the committed file).
- **Counts:** fewer points than `MIN_POINTS` for the region means a broken download.
- Downloads are over HTTPS; the SHA-256 of the source is recorded in `.cache/` and above.

`coast_facing.py` is a Python port of the app's own facing calculation: the nearest stretch of
coastline to the point, land on its left, averaged over 150 m each way; unknown more than 250 m
inland or 1 km out to sea.

## Known limitations

- Harbours, rivers and estuaries are not mapped as `natural=coastline` in OpenStreetMap (Sydney
  Harbour, the Brisbane River), so they are not in the file.
- Outside the coverage boxes there is no data.
- The file is as old as its source date.

## Size against accuracy (measured 2026-11-22)

This is what the coverage and tolerance were chosen from. Tolerance is the Douglas-Peucker
tolerance in metres; 0 is the whole database, every point kept. Australia's rows come from the
world run; a build of Australia alone differs by a few points at the region's edge.

Source: `coastlines-split-4326.zip`, dated 2026-11-20, SHA-256 `03907819bde6a36d6f949f51270704b81bb4d0fc5f8e776dccd910d540d61c65`.
881,860 records, 881,860 lines, 79,244,629 points. Joined into 835,926 lines (51,876 joins).
Points at a source cut that joining let the simplifier drop: 5 m: 28,401, 10 m: 34,540, 20 m: 38,848, 40 m: 41,754.

**Table 1: size.** File is what the APK grows by (the tiles are already deflated).

| Region | Tolerance (m) | Scale | Tile (°) | Points | Tiles | Directory KB | Data KB | **File KB** | Largest tile KB (deflated / raw) | 99% tile KB (deflated / raw) | Directory heap KB |
|---|---|---|---|---|---|---|---|---|---|---|---|
| world | 0 | 1e5 | 0.25 | 79,154,544 | 39,339 | 266 | 129,834 | **130,100** | 284 / 440 | 36 / 51 | 615 |
| world | 0 | 1e5 | 1 | 78,986,499 | 6,918 | 53 | 128,614 | **128,667** | 1,014 / 1,489 | 245 / 337 | 108 |
| world | 5 | 1e5 | 0.25 | 31,121,049 | 39,337 | 256 | 69,694 | **69,950** | 132 / 150 | 18 / 20 | 615 |
| world | 5 | 1e5 | 1 | 30,942,214 | 6,918 | 51 | 68,398 | **68,449** | 476 / 535 | 117 / 132 | 108 |
| world | 10 | 1e5 | 0.25 | 20,582,259 | 39,329 | 251 | 51,950 | **52,201** | 91 / 100 | 13 / 14 | 615 |
| world | 10 | 1e5 | 1 | 20,404,100 | 6,917 | 51 | 50,630 | **50,681** | 347 / 388 | 87 / 97 | 108 |
| world | 20 | 1e5 | 0.25 | 12,982,834 | 39,320 | 245 | 36,917 | **37,162** | 58 / 64 | 9 / 10 | 614 |
| world | 20 | 1e5 | 1 | 12,807,246 | 6,916 | 50 | 35,514 | **35,564** | 236 / 271 | 60 / 68 | 108 |
| world | 40 | 1e5 | 0.25 | 7,745,669 | 39,286 | 238 | 24,699 | **24,938** | 30 / 34 | 6 / 7 | 614 |
| world | 40 | 1e5 | 1 | 7,575,229 | 6,910 | 48 | 23,190 | **23,238** | 150 / 178 | 38 / 45 | 108 |
| world | 5 | 1e6 | 1 | 30,942,962 | 6,918 | 52 | 100,675 | **100,727** | 712 / 833 | 179 / 207 | 108 |
| australia | 0 | 1e5 | 0.25 | 1,996,211 | 1,576 | 11 | 3,522 | **3,534** | 35 / 49 | 17 / 25 | 25 |
| australia | 0 | 1e5 | 1 | 1,990,329 | 299 | 2 | 3,460 | **3,462** | 171 / 223 | 87 / 118 | 5 |
| australia | 5 | 1e5 | 0.25 | 981,872 | 1,576 | 11 | 2,178 | **2,189** | 22 / 26 | 10 / 11 | 25 |
| australia | 5 | 1e5 | 1 | 975,966 | 299 | 2 | 2,107 | **2,109** | 105 / 126 | 36 / 41 | 5 |
| australia | 10 | 1e5 | 0.25 | 682,855 | 1,575 | 11 | 1,686 | **1,697** | 16 / 18 | 7 / 9 | 25 |
| australia | 10 | 1e5 | 1 | 676,967 | 299 | 2 | 1,616 | **1,618** | 81 / 98 | 26 / 31 | 5 |
| australia | 20 | 1e5 | 0.25 | 460,035 | 1,575 | 10 | 1,258 | **1,269** | 11 / 12 | 5 / 7 | 25 |
| australia | 20 | 1e5 | 1 | 454,193 | 299 | 2 | 1,187 | **1,189** | 61 / 77 | 20 / 23 | 5 |
| australia | 40 | 1e5 | 0.25 | 295,943 | 1,571 | 10 | 898 | **908** | 7 / 9 | 4 / 5 | 25 |
| australia | 40 | 1e5 | 1 | 290,172 | 299 | 2 | 826 | **828** | 44 / 58 | 14 / 17 | 5 |
| australia | 5 | 1e6 | 1 | 975,987 | 299 | 2 | 3,081 | **3,083** | 157 / 195 | 57 / 67 | 5 |

**Table 2: accuracy.** Worst error over the nine beaches against the Overpass captures, and over every spot against the full-detail source. A state change is a KNOWN, UNCERTAIN or UNKNOWN that differs from the capture (the nine) or from the full-detail source (the others).

| Region | Tolerance (m) | Scale | Tile (°) | Worst against the captures | Worst against full detail | State changes |
|---|---|---|---|---|---|---|
| world | 0 | 1e5 | 0.25 | 0.5° (Noosa) | 0.5° (Noosa) | none |
| world | 0 | 1e5 | 1 | 0.5° (Noosa) | 0.5° (Noosa) | none |
| world | 5 | 1e5 | 0.25 | 2.6° (Noosa) | 4.9° (Unstad (Lofoten)) | none |
| world | 5 | 1e5 | 1 | 2.6° (Noosa) | 4.9° (Unstad (Lofoten)) | none |
| world | 10 | 1e5 | 0.25 | 2.6° (Noosa) | 7.0° (Unstad (Lofoten)) | none |
| world | 10 | 1e5 | 1 | 2.6° (Noosa) | 7.0° (Unstad (Lofoten)) | none |
| world | 20 | 1e5 | 0.25 | 4.7° (Snapper Rocks) | 7.0° (Unstad (Lofoten)) | none |
| world | 20 | 1e5 | 1 | 4.7° (Snapper Rocks) | 7.0° (Unstad (Lofoten)) | none |
| world | 40 | 1e5 | 0.25 | 3.4° (Palm Beach ocean) | 15.5° (Unstad (Lofoten)) | none |
| world | 40 | 1e5 | 1 | 3.4° (Palm Beach ocean) | 15.5° (Unstad (Lofoten)) | none |
| world | 5 | 1e6 | 1 | 2.5° (Noosa) | 5.1° (Unstad (Lofoten)) | none |
| australia | 0 | 1e5 | 0.25 | 0.5° (Noosa) | 0.5° (Noosa) | none |
| australia | 0 | 1e5 | 1 | 0.5° (Noosa) | 0.5° (Noosa) | none |
| australia | 5 | 1e5 | 0.25 | 2.6° (Noosa) | 2.6° (Noosa) | none |
| australia | 5 | 1e5 | 1 | 2.6° (Noosa) | 2.6° (Noosa) | none |
| australia | 10 | 1e5 | 0.25 | 2.6° (Noosa) | 2.6° (Noosa) | none |
| australia | 10 | 1e5 | 1 | 2.6° (Noosa) | 2.6° (Noosa) | none |
| australia | 20 | 1e5 | 0.25 | 4.7° (Snapper Rocks) | 4.7° (Snapper Rocks) | none |
| australia | 20 | 1e5 | 1 | 4.7° (Snapper Rocks) | 4.7° (Snapper Rocks) | none |
| australia | 40 | 1e5 | 0.25 | 3.4° (Palm Beach ocean) | 3.4° (Palm Beach ocean) | none |
| australia | 40 | 1e5 | 1 | 3.4° (Palm Beach ocean) | 3.4° (Palm Beach ocean) | none |
| australia | 5 | 1e6 | 1 | 2.5° (Noosa) | 2.5° (Noosa) | none |

**Full-detail source at each spot** (the reference)

- Bondi (-33.8915, 151.2767): 149.6° KNOWN (agree 0.995; 52 m, land side)
- Manly (-33.7969, 151.2875): 70.6° KNOWN (agree 0.993; 94 m, land side)
- Palm Beach ocean (-33.5985, 151.3255): 66.0° KNOWN (agree 0.975; 15 m, sea side)
- Pittwater side (-33.595, 151.3185): 256.2° KNOWN (agree 0.856; 81 m, sea side)
- Camp Cove (-33.8392, 151.2783): UNKNOWN (396 m, land side)
- Noosa (-26.3866, 153.087): 25.7° KNOWN (agree 0.969; 169 m, land side)
- Snapper Rocks (-28.1632, 153.55): 52.5° KNOWN (agree 0.908; 41 m, land side)
- St Kilda (-37.8676, 144.974): 234.9° KNOWN (agree 0.995; 32 m, land side)
- Brisbane River (-27.473, 153.03): UNKNOWN (no coastline)
- Unstad (Lofoten) (68.269, 13.578): 304.2° KNOWN (agree 0.978; 117 m, sea side)
- Thulusdhoo (Maldives) (4.3725, 73.6535): 161.7° KNOWN (agree 0.887; 59 m, land side)
- Taveuni (Fiji), east of 180 (-16.79, -179.997): 324.8° KNOWN (agree 0.992; 56 m, sea side)
- Taveuni (Fiji), west of 180 (-16.79, 179.999): 312.5° KNOWN (agree 0.975; 320 m, sea side)
- Pipeline (Oahu) (21.666, -158.0545): 310.2° KNOWN (agree 0.999; 274 m, sea side)
- Hossegor (France) (43.673, -1.4436): 273.9° KNOWN (agree 0.999; 97 m, sea side)
- Jeffreys Bay (South Africa) (-34.032, 24.933): 69.7° KNOWN (agree 0.990; 60 m, land side)
- Raglan, Manu Bay (New Zealand) (-37.82, 174.813): 10.8° KNOWN (agree 0.964; 93 m, sea side)

**Overpass captures** (what the app works out today)

- Bondi: 149.6° KNOWN (agree 0.995; 52 m, land side)
- Manly: 70.6° KNOWN (agree 0.993; 94 m, land side)
- Palm Beach ocean: 66.0° KNOWN (agree 0.975; 15 m, sea side)
- Pittwater side: 256.2° KNOWN (agree 0.856; 81 m, sea side)
- Camp Cove: UNKNOWN (396 m, land side)
- Noosa: 25.7° KNOWN (agree 0.969; 169 m, land side)
- Snapper Rocks: 52.5° KNOWN (agree 0.908; 41 m, land side)
- St Kilda: 234.9° KNOWN (agree 0.995; 32 m, land side)
- Brisbane River: UNKNOWN (no coastline)

Run time 7.2 min with 7 worker processes; peak memory of the main process 2,529 MB.

Decided 2026-11-22: bundle Australia, not simplified, in 0.25 degree tiles. The whole world with
every point is 130 MB, and 25 MB even at 40 m, where small coves drift by up to 15 degrees.
Downloading world tiles from the public repo (about 20 to 100 KB each) is possible later without
changing the format.
