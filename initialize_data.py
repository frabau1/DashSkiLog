"""Create the local data files required by a fresh Ski Log installation."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd
import pandas as pd

from ski_stats import RAW_LOG_COLUMNS, write_table

DATA_DIR = Path('Data')
BOUNDARY_FILE = 'ne_10m_admin_1_states_provinces.parquet'
CATALOG_COLUMNS = ('id', 'Resort', 'ResortOriginal', 'ResortKey', 'status',
                   'type', 'runConvention', 'code_hasc')
WISHLIST_COLUMNS = ('Resort', 'Region', 'Resort ID')


def _create_if_missing(path, write):
    """Publish a complete file without replacing one created by another process."""
    if path.exists():
        return

    with NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as temp:
        staged = Path(temp.name)
    try:
        write(staged)
        try:
            os.link(staged, path)
        except FileExistsError:
            pass
    finally:
        staged.unlink()


def _empty_geodata(columns):
    """Return a GeoParquet-compatible frame, including geometry and its CRS."""
    fields = {column: pd.Series(dtype='string') for column in columns}
    return gpd.GeoDataFrame(fields, geometry=gpd.GeoSeries(crs='EPSG:4326'))


def initialize_data(data_dir=DATA_DIR):
    """Create empty logs and offline catalog placeholders for any missing files."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    # Explicit dtypes let .str and .dt operations work before the first entry.
    for name, columns in (('Detail_Log.parquet', RAW_LOG_COLUMNS),
                          ('WishList.parquet', WISHLIST_COLUMNS)):
        frame = pd.DataFrame({
            column: pd.Series(dtype='datetime64[ns]' if column == 'Date' else 'string')
            for column in columns
        })
        _create_if_missing(data_dir / name, lambda path: write_table(frame, path))

    # Refresh Resort Data fills these with public data when a network is available.
    for name, columns in (
        ('ski_areas.parquet', (*CATALOG_COLUMNS, 'activities', 'sources', 'wikidataID')),
        ('ski_areas_centroids.parquet', CATALOG_COLUMNS),
        ('All_Operating_Resorts.parquet', CATALOG_COLUMNS),
        (BOUNDARY_FILE, ('code_hasc',)),
    ):
        _create_if_missing(
            data_dir / name,
            lambda path: _empty_geodata(columns).to_parquet(path, index=False, compression='zstd'),
        )
    _create_if_missing(
        data_dir / 'resort_elevations.json',
        lambda path: path.write_text('{}\n', encoding='utf-8'),
    )


if __name__ == '__main__':
    initialize_data()
