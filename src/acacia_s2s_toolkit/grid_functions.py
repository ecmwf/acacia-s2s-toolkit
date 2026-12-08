# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# Added: warnings, used by the area selection below.
import warnings

import geopandas as gpd
import numpy as np
from cartopy.io.shapereader import natural_earth
from shapely.affinity import translate  # Added: for the 180 degree line gaps

# functions to support grid alignment
# Domain bounds mapping
# Each bounding box is in the form: [north, west, south, east]
DOMAIN_BOUNDS = {
        "westafrica":      [20, -20, 0, 25],
        "waf":             [20, -20, 0, 25],

        "centralafrica":   [15, 5, -15, 35],
        "caf":             [15, 5, -15, 35],

        "eastafrica":      [18, 22, -15, 52],
        "eaf":             [18, 22, -15, 52],

        "southernafrica":  [0, 10, -35, 42],
        "saf":             [0, 10, -35, 42],

        "northwestafrica": [38, -20, 12, 10],
        "nwa":             [38, -20, 12, 10],

        "northeastafrica": [38, 10, 12, 52],
        "nea":             [38, 10, 12, 52],

        "madagascar":      [-10, 42, -28, 54],
        "mdg":             [-10, 42, -28, 54],
}

def match_domain_from_bbox_bounds(bbox_bounds, tol=1e-6):
    """
    Check whether the provided bbox matches one of the predefined domains.
    """
    bbox = list(map(float, bbox_bounds))
    for name, bounds in DOMAIN_BOUNDS.items():
        bounds = list(map(float, bounds))
        if all(abs(a - b) <= tol for a, b in zip(bounds, bbox)):
            return name
    return None

# Added: parts of a country further than this from its main landmass are left out.
MAX_GAP_DEGREES = 7.0


def _main_parts(country):
    """
    Split a country into its main landmass plus nearby parts, and distant parts.

    Starts from the largest polygon and keeps adding polygons within
    MAX_GAP_DEGREES of one already kept, also measuring across the 180 degree line.
    """
    polygons = []
    for geometry in country.geometry:
        polygons.extend(getattr(geometry, "geoms", [geometry]))
    # square degrees shrink towards the poles, so weight by cos(latitude)
    polygons.sort(key=lambda p: p.area * np.cos(np.radians(p.centroid.y)), reverse=True)

    kept, distant = polygons[:1], polygons[1:]
    added = True
    while added:
        added = False
        for polygon in list(distant):
            near = any(
                translate(polygon, xoff=shift).distance(other) <= MAX_GAP_DEGREES
                for other in kept
                for shift in (-360, 0, 360)
            )
            if near:
                kept.append(polygon)
                distant.remove(polygon)
                added = True
    return kept, distant


def get_country_bbox_bounds(country_name, resolution="110m"):
    """
    Get bounding box for a country from Natural Earth.

    Distant territories (further than MAX_GAP_DEGREES from the main landmass)
    are left out, with a warning. To include them, give the bounds explicitly.

    Parameters
    ----------
    country_name : str
        Country name as stored in Natural Earth 'ADMIN' field.
    resolution : str
        Natural Earth resolution. '110m' is sufficient for coarse grids.

    Returns
    -------
    list[float]
        Bounding box [north, west, south, east].
    """
    shpfilename = natural_earth(
        resolution=resolution,
            category="cultural",
            name="admin_0_countries"
    )

    world = gpd.read_file(shpfilename)

    country_name_norm = country_name.strip().casefold()
    admin_norm = world["ADMIN"].astype(str).str.strip().str.casefold()

    country = world[admin_norm == country_name_norm]

    if country.empty:
        raise ValueError(
            f"Country '{country_name}' not found in Natural Earth country boundaries."
        )

    # Changed: the box used to cover every territory, however far away.
    kept, distant = _main_parts(country)
    if distant:
        full = [round(float(country.total_bounds[i]), 2) for i in (3, 0, 1, 2)]
        warnings.warn(
            f"The box for '{country_name}' leaves out distant territories. "
            f"To include them, pass area={full} [north, west, south, east].",
            UserWarning,
            stacklevel=2,
        )

    minx, miny, maxx, maxy = gpd.GeoSeries(kept).total_bounds

    return [round(float(maxy), 2),
                round(float(minx), 2),
                round(float(miny), 2),
                round(float(maxx), 2)]

# Added: one place that turns the area arguments into a bounding box, replacing
# the same logic that was copied into download_forecast and download_hindcast.
def resolve_area(area=None, country_name=None, region_name=None, bbox_bounds=None):
    """
    Work out which area to download.

    Parameters
    ----------
    area : str or sequence of float, optional
        A predefined region name, a country name, or [north, west, south, east].
        None (with no old argument) means the whole globe.
    country_name, region_name, bbox_bounds : optional
        Deprecated. Use ``area``.

    Returns
    -------
    tuple
        (bbox_bounds, country_name, region_name); the names are None if unused.
    """
    old = {"country_name": country_name, "region_name": region_name, "bbox_bounds": bbox_bounds}
    used = [name for name, value in old.items() if value is not None]
    if area is not None and used:
        raise ValueError(f"Use either 'area' or {', '.join(used)}, not both.")
    if used:
        warnings.warn(
            f"{', '.join(used)} will be removed in a future release; use 'area' instead.",
            DeprecationWarning,
            stacklevel=3,  # point at the line that called the download function
        )

    if isinstance(area, str):
        key = area.lower().replace(" ", "")
        if key in DOMAIN_BOUNDS:
            return list(DOMAIN_BOUNDS[key]), None, key
        try:
            return get_country_bbox_bounds(area), area, None
        except ValueError as error:
            raise ValueError(
                f"Unknown area '{area}': not a country, or one of the regions "
                f"{list(DOMAIN_BOUNDS)}."
            ) from error

    if country_name is not None:
        return get_country_bbox_bounds(country_name), country_name, None

    if region_name is not None:
        key = region_name.lower().replace(" ", "")
        if key not in DOMAIN_BOUNDS:
            raise ValueError(
                f"Unsupported region_name '{region_name}'. "
                f"Choose from {list(DOMAIN_BOUNDS)}."
            )
        return list(DOMAIN_BOUNDS[key]), None, key

    bounds = area if area is not None else bbox_bounds
    if bounds is None:
        return [90, -180, -90, 180], None, None
    if len(bounds) != 4:
        raise ValueError("A box must be [north, west, south, east].")
    return list(bounds), None, match_domain_from_bbox_bounds(bounds)


def format_coord(value, lat=True):
    """
    Format coordinate values for filename construction.
    """
    hemi = "N" if lat and value >= 0 else "S" if lat else "E" if value >= 0 else "W"
    return f"{abs(value)}{hemi}"

def snap_bbox_to_grid_containing(bbox_bounds, grid="1.5x1.5"):
    """
    Snap bbox [north, west, south, east] to the nearest valid bounds on the
    global grid such that the resulting bbox fully CONTAINS the original bbox.
    """
    north, west, south, east = map(float, bbox_bounds)

    grid_clean = grid.replace("/", "x")
    dlon, dlat = map(float, grid_clean.split("x"))

    snapped_north = np.ceil(north / dlat) * dlat
    snapped_south = np.floor(south / dlat) * dlat
    snapped_west = np.floor(west / dlon) * dlon
    snapped_east = np.ceil(east / dlon) * dlon

    snapped_north = min(90.0, snapped_north)
    snapped_south = max(-90.0, snapped_south)
    snapped_west = max(-180.0, snapped_west)
    snapped_east = min(180.0, snapped_east)

    return [
            round(snapped_north, 6),
            round(snapped_west, 6),
            round(snapped_south, 6),
            round(snapped_east, 6)
        ]

