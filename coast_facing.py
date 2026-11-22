"""Which way a coast faces at a point, from coastline ways.

Port of app/src/main/java/com/dunskii/neptunesforecast/utils/CoastFacing.kt (coastFacing()).
Keep it in step: the Kotlin real-asset test is the authority. build_coastline.py uses this port to
measure a coastline asset before it is committed. Standard library only.
"""

import math

# The same thresholds as CoastFacing.kt
COAST_LAND_SIDE_MAX_METRES = 250.0
COAST_SEA_SIDE_MAX_METRES = 1_000.0
COAST_HALF_SPAN_METRES = 150.0
COAST_MIN_AGREEMENT = 0.8

KNOWN = "KNOWN"
UNCERTAIN = "UNCERTAIN"
UNKNOWN = "UNKNOWN"

METRES_PER_DEGREE_LNG = 111_320.0
METRES_PER_DEGREE_LAT = 110_540.0


class Facing:
    """The facing in degrees from north (None when unknown), its state, and what led to it"""

    def __init__(self, degrees, state, agreement=None, distance=None, sea_side=None):
        self.degrees = degrees
        self.state = state
        self.agreement = agreement
        self.distance = distance  # metres to the nearest coastline, None when there is none
        self.sea_side = sea_side  # True when the point is on the sea side of it

    def side(self):
        if self.distance is None:
            return "no coastline"
        return f"{self.distance:.0f} m, {'sea' if self.sea_side else 'land'} side"


def coast_facing(latitude, longitude, ways):
    """[ways] is a list of ways, each a list of (lat, lng) in the way's order (land on the left)."""
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return Facing(None, UNKNOWN)
    finite = [[p for p in way if math.isfinite(p[0]) and math.isfinite(p[1])] for way in ways]
    lines = [[_to_local(latitude, longitude, p) for p in way] for way in _joined(finite)]
    lines = [line for line in lines if len(line) >= 2]

    # The nearest stretch: which line, which segment, and how far along it
    best = None
    for line_index, points in enumerate(lines):
        for i in range(len(points) - 1):
            distance, t = _distance_to_segment(points[i], points[i + 1])
            if best is None or distance < best[0]:
                best = (distance, line_index, i, t)
    if best is None:
        return Facing(None, UNKNOWN)
    distance, line_index, segment, t = best
    points = lines[line_index]
    a = points[segment]
    b = points[segment + 1]

    # Land is on the left of the way; the point (the origin) on the right is on the sea side
    cross = (b[0] - a[0]) * (0 - a[1]) - (b[1] - a[1]) * (0 - a[0])
    sea_side = cross < 0
    limit = COAST_SEA_SIDE_MAX_METRES if sea_side else COAST_LAND_SIDE_MAX_METRES
    if distance > limit:
        return Facing(None, UNKNOWN, None, distance, sea_side)

    mean = _circular_mean(_span(points, segment, t))
    if mean is None:
        return Facing(None, UNKNOWN, None, distance, sea_side)
    degrees, agreement = mean
    state = UNCERTAIN if agreement < COAST_MIN_AGREEMENT else KNOWN
    return Facing(degrees, state, agreement, distance, sea_side)


def angle_difference(a, b):
    """The smallest difference between two compass directions, 0 to 180"""
    d = abs(a - b) % 360.0
    return 360.0 - d if d > 180.0 else d


# Local metres around the point: x east, y north. Close enough over a few kilometres
def _to_local(lat0, lng0, point):
    d_lng = point[1] - lng0
    if d_lng > 180:
        d_lng -= 360
    if d_lng < -180:
        d_lng += 360
    return (d_lng * METRES_PER_DEGREE_LNG * math.cos(math.radians(lat0)),
            (point[0] - lat0) * METRES_PER_DEGREE_LAT)


# Joins ways where one ends at the start of another, so a span can run on past a way's end
def _joined(ways):
    lines = [list(way) for way in ways if len(way) >= 2]
    changed = True
    while changed:
        changed = False
        for i in range(len(lines)):
            for j in range(len(lines)):
                if i != j and lines[i][-1] == lines[j][0]:
                    lines[i].extend(lines[j][1:])
                    del lines[j]
                    changed = True
                    break
            if changed:
                break
    return lines


# Distance from the origin to the segment a-b, and how far along it the nearest point is (0 to 1)
def _distance_to_segment(a, b):
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length_squared = dx * dx + dy * dy
    t = 0.0 if length_squared == 0.0 else min(1.0, max(0.0, -(a[0] * dx + a[1] * dy) / length_squared))
    return math.hypot(a[0] + t * dx, a[1] + t * dy), t


# The facing (bearing + 90) and length of each stretch within the half span either side of the nearest point
def _span(points, segment, t):
    pieces = []
    first = _segment_length(points, segment)

    left = COAST_HALF_SPAN_METRES
    i = segment
    while i < len(points) - 1 and left > 0:
        length = min(left, first * (1 - t) if i == segment else _segment_length(points, i))
        if length > 0:
            pieces.append((_facing_of(points[i], points[i + 1]), length))
        left -= length
        i += 1

    left = COAST_HALF_SPAN_METRES
    i = segment
    while i >= 0 and left > 0:
        length = min(left, first * t if i == segment else _segment_length(points, i))
        if length > 0:
            pieces.append((_facing_of(points[i], points[i + 1]), length))
        left -= length
        i -= 1
    return pieces


def _segment_length(points, i):
    return math.hypot(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1])


# The compass bearing of a to b, plus 90: the side the sea is on
def _facing_of(a, b):
    return (math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) + 90.0) % 360.0


# The weighted circular mean in degrees, and how well the angles agree (0 to 1); None when they cancel out
def _circular_mean(angles):
    total = sum(weight for _, weight in angles)
    if total <= 0:
        return None
    s = sum(weight * math.sin(math.radians(angle)) for angle, weight in angles)
    c = sum(weight * math.cos(math.radians(angle)) for angle, weight in angles)
    if s == 0.0 and c == 0.0:
        return None
    return math.degrees(math.atan2(s, c)) % 360.0, math.hypot(s, c) / total
