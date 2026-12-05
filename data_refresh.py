"""Refresh the resort dataset from OpenSkiData and write compact GeoParquet."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import pandas as pd
import requests

import ski_stats as ss
from initialize_data import BOUNDARY_FILE, DATA_DIR

BOUNDARY_URL = 'https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_admin_1_states_provinces.zip'
METADATA_URL = 'https://tiles.openskimap.org/metadata.json'
SKI_AREAS_URL = 'https://tiles.openskimap.org/geojson/ski_areas.geojson'
STATE_FILE = DATA_DIR / 'openskidata_refresh.json'
COOLDOWN = timedelta(hours=24)


def _json_value(value):
    if value is None:
        return None
    if hasattr(value, 'item'):
        value = value.item()
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _elevation_m(statistics):
    if not isinstance(statistics, dict):
        return None
    try:
        low = float(statistics['minElevation'])
        high = float(statistics['maxElevation'])
    except (KeyError, TypeError, ValueError):
        return None
    # Negative elevation values in the source are known data errors/sentinels.
    if low < 0 or high < low:
        return None
    return round(high - low, 1)


def _missing_scalar(value):
    if value is None:
        return True
    if isinstance(value, (list, tuple, dict)) or hasattr(value, 'tolist'):
        return False
    return bool(pd.isna(value))


def _stable_resort_id(properties):
    wikidata_id = properties.get('wikidataID')
    if _missing_scalar(wikidata_id):
        wikidata_id = properties.get('wikidataId')
    if not _missing_scalar(wikidata_id):
        wikidata_id = str(wikidata_id).strip()
        if wikidata_id:
            return f'wikidata:{wikidata_id}'
    sources = properties.get('sources')
    if sources is None or (isinstance(sources, float) and pd.isna(sources)):
        sources = []
    if hasattr(sources, 'tolist'):
        sources = sources.tolist()
    if isinstance(sources, str):
        try:
            sources = json.loads(sources)
        except json.JSONDecodeError:
            sources = []
    if isinstance(sources, dict):
        sources = [sources]
    if not isinstance(sources, (list, tuple)):
        sources = []
    priority = {'openstreetmap': 0, 'skimap.org': 1}
    candidates = sorted(
        (source for source in sources if isinstance(source, dict) and source.get('id') and source.get('type')),
        key=lambda source: priority.get(str(source['type']).lower(), 9),
    )
    if candidates:
        source = candidates[0]
        return f"{str(source['type']).lower()}:{source['id']}"
    return None


def _activities_text(values):
    if hasattr(values, 'tolist'):
        values = values.tolist()
    if values is None or (isinstance(values, float) and pd.isna(values)):
        return ''
    if isinstance(values, (list, tuple)):
        return ', '.join(map(str, values))
    return str(values)


def _json_text(value):
    if hasattr(value, 'tolist'):
        value = value.tolist()
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ''
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, separators=(',', ':'))
    return str(value)


def _region_aliases(value):
    if value is None or pd.isna(value):
        return set()
    text = str(value).strip().casefold()
    return {text, text.split('.')[-1]} if text else set()


def _backfill_resort_ids(fileloc, centroids):
    if not Path(fileloc).exists():
        return 0
    table = ss.read_table(fileloc)
    if 'Resort ID' not in table:
        table['Resort ID'] = pd.NA
    names = {}
    for row in centroids[['Resort', 'ResortKey', 'code_hasc']].dropna(subset=['ResortKey']).itertuples(index=False):
        name = str(row.Resort).strip().casefold()
        names.setdefault(name, []).append((str(row.ResortKey), _region_aliases(row.code_hasc)))

    count = 0
    for index, row in table[table['Resort ID'].isna()].iterrows():
        resort_name = row.get('Resort')
        resort_name = '' if resort_name is None or pd.isna(resort_name) else str(resort_name)
        candidates = names.get(resort_name.strip().casefold(), [])
        keys = {key for key, _regions in candidates}
        if len(keys) > 1:
            requested_region = _region_aliases(row.get('Region'))
            keys = {
                key for key, regions in candidates
                if requested_region & regions
            }
        if len(keys) == 1:
            table.at[index, 'Resort ID'] = keys.pop()
            count += 1
    if count:
        ss.write_table(table, fileloc)
    return count


def _load_boundary_file():
    """Download Natural Earth boundaries when the local placeholder is empty."""
    path = DATA_DIR / BOUNDARY_FILE
    if path.exists() and not ss.read_geodata(path).empty:
        return path

    # Validate and stage the public boundary data before replacing the placeholder.
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as temporary_dir:
        download = Path(temporary_dir) / 'boundaries.zip'
        with requests.get(BOUNDARY_URL, stream=True, timeout=(30, 120)) as response:
            response.raise_for_status()
            with download.open('wb') as file:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    file.write(chunk)
        boundaries = gpd.read_file(f'zip://{download}')
        if boundaries.empty or 'code_hasc' not in boundaries.columns:
            raise ValueError('Natural Earth boundaries are missing region codes.')
        staged = Path(temporary_dir) / BOUNDARY_FILE
        boundaries[['code_hasc', 'geometry']].to_parquet(staged, index=False, compression='zstd')
        os.replace(staged, path)
    return path


def refresh_dataset():
    """Check for a new build, obey the daily download limit, and refresh files."""
    metadata_response = requests.get(METADATA_URL, timeout=60)
    metadata_response.raise_for_status()
    metadata = metadata_response.json()
    build_time = metadata.get('run', {}).get('finishedAt')
    if not build_time:
        raise ValueError('OpenSkiData metadata is missing the build timestamp.')

    state = {}
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            state = {}

    last_download = state.get('downloadedAt')
    # A missing catalog can be rebuilt even when old refresh metadata remains.
    catalog_path = DATA_DIR / 'ski_areas_centroids.parquet'
    catalog_ready = catalog_path.exists() and not ss.read_geodata(catalog_path).empty
    if last_download and catalog_ready:
        try:
            last_download_dt = datetime.fromisoformat(last_download.replace('Z', '+00:00'))
            if datetime.now(timezone.utc) - last_download_dt < COOLDOWN:
                return {
                    'updated': False,
                    'message': 'OpenSkiData downloads are limited to once per day. Try again after 24 hours.',
                }
        except ValueError:
            pass

    if catalog_ready and state.get('sourceBuild') == build_time:
        return {
            'updated': False,
            'message': f'The resort dataset is already current (build {build_time}).',
        }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp_paths = []
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb', suffix='.geojson', prefix='ski-areas-', dir=DATA_DIR, delete=False
        ) as download_file:
            geojson_path = Path(download_file.name)
            temp_paths.append(geojson_path)
            response = requests.get(SKI_AREAS_URL, stream=True, timeout=(30, 300))
            response.raise_for_status()
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    download_file.write(chunk)

        source = gpd.read_file(geojson_path)
        expected_count = metadata.get('counts', {}).get('skiAreas', {}).get('total')
        if expected_count and len(source) != int(expected_count):
            raise ValueError(
                f'Downloaded {len(source)} ski areas, but metadata reports {expected_count}.'
            )
        if 'id' not in source or 'name' not in source or 'statistics' not in source:
            raise ValueError('Downloaded ski-area data is missing required id/name/statistics fields.')

        elevations = {
            str(row.id): _elevation_m(row.statistics)
            for row in source[['id', 'statistics']].itertuples(index=False)
        }
        stable_ids = {
            str(properties.get('id')): _stable_resort_id(properties)
            for properties in source.drop(columns='geometry').to_dict(orient='records')
            if properties.get('id') is not None
        }

        centroids = ss.get_shapefile(
            str(geojson_path), worldloc=_load_boundary_file(),
            force_refresh=True, write_operating=False,
        )
        centroids['ResortKey'] = centroids['id'].astype(str).map(stable_ids)
        centroid_columns = [
            column for column in
            ['id', 'Resort', 'ResortOriginal', 'ResortKey', 'status', 'type', 'runConvention', 'code_hasc', 'geometry']
            if column in centroids.columns
        ]
        centroids = centroids[centroid_columns].copy()
        if centroids.empty or 'code_hasc' not in centroids:
            raise ValueError('Could not create resort centroids and region codes from the download.')

        source_lean = source[
            [column for column in
             ['id', 'name', 'wikidataID', 'sources', 'activities', 'status', 'type', 'runConvention', 'geometry']
             if column in source.columns]
        ].rename(columns={'name': 'Resort'}).copy()
        if 'activities' in source_lean:
            source_lean['activities'] = source_lean['activities'].map(_activities_text)
        if 'sources' in source_lean:
            source_lean['sources'] = source_lean['sources'].map(_json_text)
        source_lean['ResortKey'] = source_lean['id'].astype(str).map(stable_ids)

        operating = centroids[centroids['status'] == 'operating'].copy()
        build_state = {
            'sourceBuild': build_time,
            'downloadedAt': datetime.now(timezone.utc).isoformat(),
            'sourceUrl': SKI_AREAS_URL,
            'featureCount': int(len(source)),
            'centroidCount': int(len(centroids)),
        }

        staged = {}
        for filename, frame in (
            ('ski_areas.parquet', source_lean),
            ('ski_areas_centroids.parquet', centroids),
            ('All_Operating_Resorts.parquet', operating),
        ):
            fd, path = tempfile.mkstemp(prefix=f'.{filename}.', suffix='.tmp', dir=DATA_DIR)
            os.close(fd)
            stage_path = Path(path)
            temp_paths.append(stage_path)
            frame.to_parquet(stage_path, index=False, compression='zstd')
            staged[filename] = stage_path

        fd, elevation_path = tempfile.mkstemp(prefix='.resort-elevations.', suffix='.tmp', dir=DATA_DIR)
        os.close(fd)
        elevation_stage = Path(elevation_path)
        temp_paths.append(elevation_stage)
        elevation_stage.write_text(json.dumps(elevations, separators=(',', ':')), encoding='utf-8')
        staged['resort_elevations.json'] = elevation_stage

        fd, state_path = tempfile.mkstemp(prefix='.refresh-state.', suffix='.tmp', dir=DATA_DIR)
        os.close(fd)
        state_stage = Path(state_path)
        temp_paths.append(state_stage)
        state_stage.write_text(json.dumps(build_state, indent=2), encoding='utf-8')
        staged['openskidata_refresh.json'] = state_stage

        for filename, stage_path in staged.items():
            os.replace(stage_path, DATA_DIR / filename)

        log_links = _backfill_resort_ids(DATA_DIR / 'Detail_Log.parquet', centroids)
        wishlist_links = _backfill_resort_ids(DATA_DIR / 'WishList.parquet', centroids)
        for filename in ('Detail_Log.parquet', 'WishList.parquet'):
            table_path = DATA_DIR / filename
            if table_path.exists():
                ss.write_table(ss.read_table(table_path), table_path)
        ss.clear_shapefile_cache()
        return {
            'updated': True,
            'message': (
                f"Updated OpenSkiData to build {build_time}: "
                f"{len(source):,} ski areas, {len(centroids):,} downhill resorts; "
                f"linked {log_links} existing log rows and {wishlist_links} wishlist rows by stable ID."
            ),
        }
    finally:
        for path in temp_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
