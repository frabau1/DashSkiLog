#!/usr/bin/env python3
"""Convert a Ski detail log into a TravStats spreadsheet import."""

import argparse
from io import BytesIO
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import NAMESPACE_URL, uuid5

import geopandas as gpd
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font


def clean(value):
    return "" if pd.isna(value) else str(value).strip()


def region_codes(value):
    code = clean(value).casefold()
    return {code, code.rsplit(".", 1)[-1]} - {""}


def build_rows(log, catalog, excluded_names, overrides):
    by_id = defaultdict(set)
    by_name = defaultdict(set)
    resorts = {}
    has_resort_keys = "ResortKey" in catalog and catalog["ResortKey"].notna().any()
    for row in catalog.to_dict("records"):
        source_id = clean(row["id"])
        name = clean(row["Resort"])
        if not source_id or not name:
            continue
        resorts[source_id] = row
        for key in (source_id, clean(row.get("ResortKey"))):
            if key:
                by_id[key].add(source_id)
        for alias in (name, clean(row.get("ResortOriginal"))):
            if alias:
                by_name[alias.casefold()].add(source_id)

    places, visits, issues, skipped = {}, [], [], []
    for number, row in enumerate(log.to_dict("records"), 1):
        name = clean(row["Resort"])
        region = clean(row["Region"])
        key = clean(row.get("Resort ID"))
        label = f"Log row {number} ({name}{', ' + region if region else ''})"
        if name.casefold() in excluded_names:
            skipped.append(label)
            continue
        override = overrides.get((name.casefold(), region.casefold()))
        candidates = by_id.get(key) or by_id.get(override, set())
        if not override and (not key or (not candidates and not has_resort_keys)):
            candidates = by_name[name.casefold()]
        if len(candidates) > 1:
            candidates = {
                source_id for source_id in candidates
                if region_codes(region) & region_codes(resorts[source_id]["code_hasc"])
            }
        date = pd.to_datetime(row["Date"], errors="coerce")
        if len(candidates) != 1:
            reason = "ambiguous resort" if candidates else "resort not found"
            if candidates:
                reason += f" (catalog IDs: {', '.join(sorted(candidates))})"
            issues.append(f"{label}: {reason}")
            continue
        if pd.isna(date):
            issues.append(f"{label}: invalid or missing date")
            continue
        source_id = next(iter(candidates))
        resort = resorts[source_id]
        point = resort["geometry"]
        if point is None or point.is_empty or point.geom_type != "Point":
            issues.append(f"{label}: missing resort coordinates")
            continue
        if not (-90 <= point.y <= 90 and -180 <= point.x <= 180):
            issues.append(f"{label}: invalid resort coordinates")
            continue
        place_name = clean(resort["Resort"])
        # Workbook-local ID. TravStats binds this to the created or matched
        # place before processing the Visits sheet, even for identical names.
        place_id = str(uuid5(NAMESPACE_URL, f"openskimap.org/ski-area/{source_id}"))
        country = clean(resort["code_hasc"]).partition(".")[0].upper() or None
        places[source_id] = (place_id, place_name, "other", country, point.y, point.x, True, "skiing")
        notes = clean(row.get("Notes"))
        companions = clean(row.get("With"))
        if companions:
            notes = "\n".join(filter(None, (notes, f"With: {companions}")))
        visits.append((None, f"{place_name} [{place_id}]", date.date(), None, notes or None))
    return list(places.values()), visits, issues, skipped


def make_workbook(places, visits):
    workbook = Workbook()
    place_sheet = workbook.active
    place_sheet.title = "Places"
    visit_sheet = workbook.create_sheet("Visits")
    for sheet, headers, rows in (
        (place_sheet, ("ID", "Name", "Category", "Country", "Latitude", "Longitude",
                       "Visited", "Tags"), places),
        (visit_sheet, ("ID", "Place", "Visited on", "Rating", "Notes"), visits),
    ):
        sheet.append(headers)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in rows:
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
    place_sheet.column_dimensions["A"].width = 39
    place_sheet.column_dimensions["B"].width = 42
    visit_sheet.column_dimensions["B"].width = 78
    visit_sheet.column_dimensions["C"].width = 15
    visit_sheet.column_dimensions["E"].width = 55
    return workbook


def write_workbook(path, places, visits):
    workbook = make_workbook(places, visits)
    with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        workbook.save(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def export_ski_history(log, catalog):
    """Return the workbook bytes and import counts for the Ski admin panel."""
    excluded_names = {"seattle tour", "failed to go to stevens pass ski area"}
    overrides = {}
    # The legacy catalog has two Bolton Valley centroids. Use its resort pin
    # for the old log entry when both records are present.
    bolton_resort_id = "4c96292277748415c18876d198e2de459875f78f"
    if bolton_resort_id in set(catalog["id"]):
        overrides[("bolton valley resort", "vt")] = bolton_resort_id
    places, visits, issues, skipped = build_rows(
        log, catalog.to_crs(4326), excluded_names, overrides
    )
    if issues:
        raise ValueError("\n".join(issues))
    if not visits:
        raise ValueError("The ski log contains no visits.")
    buffer = BytesIO()
    make_workbook(places, visits).save(buffer)
    return buffer.getvalue(), len(places), len(visits), len(skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path,
                        default=Path(__file__).resolve().parent / "Data")
    parser.add_argument("--output", type=Path, default=Path("travstats-ski-import.xlsx"))
    parser.add_argument("--exclude-resort", action="append", default=[], metavar="NAME",
                        help="omit log rows with this exact resort name (repeatable)")
    parser.add_argument("--resort-override", action="append", nargs=3, default=[],
                        metavar=("NAME", "REGION", "CATALOG_ID"),
                        help="choose the catalog ID for a resort and region (repeatable)")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".xlsx":
        parser.error("--output must have an .xlsx extension")
    try:
        log = pd.read_parquet(args.data_dir / "Detail_Log.parquet")
        catalog = gpd.read_parquet(args.data_dir / "ski_areas_centroids.parquet").to_crs(4326)
        excluded_names = {name.strip().casefold() for name in args.exclude_resort}
        overrides = {(name.strip().casefold(), region.strip().casefold()): key.strip()
                     for name, region, key in args.resort_override}
        places, visits, issues, skipped = build_rows(log, catalog, excluded_names, overrides)
        if issues:
            parser.exit(1, "\n".join(issues) + "\nWorkbook was not written.\n")
        if not visits:
            parser.exit(1, "The ski log contains no visits.\n")
        write_workbook(args.output, places, visits)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Conversion failed: {exc}\n")
    for label in skipped:
        print(f"Excluded {label}")
    print(f"Wrote {len(places)} places and {len(visits)} visits to {args.output}")


if __name__ == "__main__":
    main()
