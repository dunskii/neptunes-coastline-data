# Data licence

`coastline.nfcl` (attached to each release of this repository) and the files in `fixtures/` are a
Derivative Database of the OpenStreetMap database: its coastline (`natural=coastline`), as
published by https://osmdata.openstreetmap.de, re-encoded and cut into tiles by
`build_coastline.py`.

**© OpenStreetMap contributors.**

This database is made available under the Open Database License:
https://opendatacommons.org/licenses/odbl/1-0/. Any rights in individual contents of the database
are licensed under the Database Contents License: https://opendatacommons.org/licenses/dbcl/1-0/.

You are free to copy, distribute, use, modify, transform and build upon this database, as long as
you credit OpenStreetMap and its contributors and, if you alter or build upon the data, distribute
the result under the same licence. See https://www.openstreetmap.org/copyright.

How this database was made from the source, so that it can be made again: run
`python build_coastline.py` (see README.md). The source file's date and SHA-256, and the SHA-256 of
each released file, are in README.md.
