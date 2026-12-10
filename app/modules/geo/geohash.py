"""Geohash cells (Niemeyer's base-32 encoding), for the nearby-search cache keys (spec 13).

Precision 5 cells are about 4.9 km x 4.9 km; precision 6 cells about 1.2 km x 0.6 km.
"""

import math

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"
EARTH_RADIUS_M = 6_371_008.8  # mean radius


def _bits(precision: int) -> tuple[int, int]:
    """(latitude bits, longitude bits): longitude takes the odd bit when the total is odd."""
    total = 5 * precision
    return total // 2, (total + 1) // 2


def cell_size(precision: int) -> tuple[float, float]:
    """(height, width) of a cell in degrees."""
    lat_bits, lng_bits = _bits(precision)
    return 180.0 / 2**lat_bits, 360.0 / 2**lng_bits


def _index(latitude: float, longitude: float, precision: int) -> tuple[int, int]:
    height, width = cell_size(precision)
    lat_bits, lng_bits = _bits(precision)
    row = min(int((latitude + 90.0) // height), 2**lat_bits - 1)
    column = min(int((longitude + 180.0) // width), 2**lng_bits - 1)
    return max(row, 0), max(column, 0)


def _encode_index(row: int, column: int, precision: int) -> str:
    lat_bits, lng_bits = _bits(precision)
    # Interleave: longitude bit first, then latitude, most significant first.
    value = 0
    lat_i, lng_i = lat_bits, lng_bits
    for position in range(5 * precision):
        if position % 2 == 0:
            lng_i -= 1
            value = (value << 1) | ((column >> lng_i) & 1)
        else:
            lat_i -= 1
            value = (value << 1) | ((row >> lat_i) & 1)
    return "".join(_BASE32[(value >> (5 * (precision - 1 - i))) & 31] for i in range(precision))


def encode(latitude: float, longitude: float, precision: int) -> str:
    return _encode_index(*_index(latitude, longitude, precision), precision)


def bounds(cell: str) -> tuple[float, float, float, float]:
    """(min_latitude, min_longitude, max_latitude, max_longitude) of a cell."""
    precision = len(cell)
    value = 0
    for char in cell:
        value = (value << 5) | _BASE32.index(char)
    row = column = 0
    for position in range(5 * precision):
        bit = (value >> (5 * precision - 1 - position)) & 1
        if position % 2 == 0:
            column = (column << 1) | bit
        else:
            row = (row << 1) | bit
    height, width = cell_size(precision)
    min_lat, min_lng = -90.0 + row * height, -180.0 + column * width
    return min_lat, min_lng, min_lat + height, min_lng + width


def centre(cell: str) -> tuple[float, float]:
    min_lat, min_lng, max_lat, max_lng = bounds(cell)
    return (min_lat + max_lat) / 2, (min_lng + max_lng) / 2


def covering(
    min_latitude: float,
    min_longitude: float,
    max_latitude: float,
    max_longitude: float,
    precision: int,
) -> list[str]:
    """Every cell that overlaps the box (the box must not cross the antimeridian)."""
    first_row, first_column = _index(min_latitude, min_longitude, precision)
    last_row, last_column = _index(max_latitude, max_longitude, precision)
    return [
        _encode_index(row, column, precision)
        for row in range(first_row, last_row + 1)
        for column in range(first_column, last_column + 1)
    ]


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in metres (within about 0.5% of the spheroid distance)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = phi2 - phi1, math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))
