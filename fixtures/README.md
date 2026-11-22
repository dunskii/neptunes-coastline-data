# Coastline captures

Overpass API responses for nine public places in eastern Australia, fetched on 2026-11-21 with
`way(around:2500,lat,lng)["natural"="coastline"];out skel geom;` and trimmed to the runs of nodes
within 1.5 km of each point. `build_coastline.py` uses them to check its port of the facing
calculation and that the source's lines run the right way round.

| File | Point | Facing | Nearest coastline |
|---|---|---|---|
| `bondi_beach.json` | -33.8915, 151.2767 | 149.6° | 52 m, land side |
| `manly_beach.json` | -33.7969, 151.2875 | 70.6° | 94 m, land side |
| `palm_beach_ocean.json` | -33.5985, 151.3255 | 66.0° | 15 m, sea side |
| `palm_beach_pittwater_side.json` | -33.5950, 151.3185 | 256.2° | 81 m, sea side |
| `camp_cove.json` | -33.8392, 151.2783 | unknown (396 m inland of the ocean cliffs) | 396 m, land side |
| `noosa_main_beach.json` | -26.3866, 153.0870 | 25.7° | 169 m, land side |
| `snapper_rocks.json` | -28.1632, 153.5500 | 52.5° | 41 m, land side |
| `st_kilda_beach.json` | -37.8676, 144.9740 | 234.9° | 32 m, land side |
| `brisbane_river_city.json` | -27.4730, 153.0300 | unknown | no coastline |

Map data © OpenStreetMap contributors, available under the Open Database License (ODbL):
https://www.openstreetmap.org/copyright
