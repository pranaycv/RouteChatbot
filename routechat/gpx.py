# Written for this project with AI assistance; no code copied from other sources.
"""The shown route as a GPX 1.1 file, so a phone app such as OsmAnd can guide along the same line.

The file has one track with every point of the route (and its height, when known),
and one waypoint for each place on the trip. Google Maps and Apple Maps cannot
open GPX files; OsmAnd, Komoot, Gaia GPS and Garmin devices can.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from xml.sax.saxutils import escape, quoteattr

MIME = "application/gpx+xml"
_ROLES = {"origin": "Start", "stop": "Stop", "destination": "End"}


def _number(value: float) -> str:
    return f"{float(value):.7f}".rstrip("0").rstrip(".")


def build_gpx(
    coordinates: Sequence[Sequence[float]],
    places: Iterable[tuple[str, str, float, float]] = (),
    name: str = "RouteChat route",
) -> str:
    """GPX text for a route line.

    coordinates: [lon, lat] or [lon, lat, elevation] points, as in the GeoJSON line.
    places: (role, name, lon, lat) for each place on the trip, in order.
    """
    if len(coordinates) < 2:
        raise ValueError("a route needs at least two points")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="RouteChat" xmlns="http://www.topografix.com/GPX/1/1">',
        f"  <metadata><name>{escape(name)}</name></metadata>",
    ]
    for role, place_name, lon, lat in places:
        label = f"{_ROLES.get(role, 'Place')}: {place_name}"
        lines.append(
            f"  <wpt lat={quoteattr(_number(lat))} lon={quoteattr(_number(lon))}>"
            f"<name>{escape(label)}</name></wpt>"
        )
    lines.append(f"  <trk><name>{escape(name)}</name><trkseg>")
    for point in coordinates:
        lon, lat = point[0], point[1]
        ele = f"<ele>{float(point[2]):.1f}</ele>" if len(point) > 2 else ""
        lines.append(f"    <trkpt lat={quoteattr(_number(lat))} lon={quoteattr(_number(lon))}>{ele}</trkpt>")
    lines.append("  </trkseg></trk>")
    lines.append("</gpx>")
    return "\n".join(lines) + "\n"
