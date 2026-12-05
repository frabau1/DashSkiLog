import numpy as np
import pandas as pd
import geopandas as gpd

RAW_LOG_COLUMNS = ['Date', 'Resort', 'Region', 'With', 'Notes', 'Resort ID']

# English display names for known Japanese resort records in OpenSkiMap.
# Keep matching against their source names and stable IDs underneath.
RESORT_DISPLAY_NAMES_BY_SOURCE_ID = {
    '8f92803adb9b1d0e7fc61dcdf9a3e6a4ace13768': 'Hakuba Cortina Snow Resort',
    '192f6e288111943ea4d81d324398fab90c275728': 'Hakuba47 Mountain Resort',
    '62f3daa02b915e9b7877e047b079bbed79bcf55d': 'Hakuba Happo-One Snow Resort',
    '927bec904732fa2fc3aab98d9699f626302bd93c': 'Nozawa Onsen Snow Resort',
    '3cb98511ef6187cef677a3b8630430c57bb0e400': 'ABLE Hakuba GORYU',
    '7662dea28e7eafc50701b9a839d22a8e13652b26': 'Yanqing National Alpine Skiing Centre',
    'e2688fc03a48ea02f1726d14cfad6a8f8ea596e1': 'Niseko United',
    '3a97e22c775f7e9083eed6d3dc7b1e3312f206c1': 'Hakuba Valley',
}

# Module-level shapefile cache (avoids re-reading World + geo every reload)
_SHAPEFILE_CACHE = {}


def _is_parquet(path):
    return str(path).lower().endswith('.parquet')


def read_table(fileloc):
    """Read a tabular log from parquet (preferred) or Excel."""
    if _is_parquet(fileloc):
        return pd.read_parquet(fileloc)
    return pd.read_excel(fileloc)


def write_table(df, fileloc):
    """Write a tabular log to parquet (preferred) or Excel."""
    if _is_parquet(fileloc):
        df.to_parquet(fileloc, index=False, compression='zstd')
    else:
        df.to_excel(fileloc, index=False)


def read_geodata(fileloc):
    """Read vector data from GeoParquet (preferred), GeoJSON, or other GDAL sources."""
    if _is_parquet(fileloc):
        frame = gpd.read_parquet(fileloc)
    else:
        frame = gpd.read_file(fileloc)
    if frame.geometry.name != 'geometry':
        frame = frame.rename_geometry('geometry')
    return frame


def preprocess(fileloc):
    """Load the ski detail log and derive Season / Trip fields."""
    S1 = read_table(fileloc)
    if 'Resort ID' not in S1.columns:
        S1['Resort ID'] = pd.NA
    S1['Resort2'] = S1['Resort'].str.strip() + ', ' + S1['Region'].str.strip()

    S1['Date'] = pd.to_datetime(S1['Date'])
    S1['Season'] = S1['Date'].dt.year + (S1['Date'].dt.month >= 9).astype(int)

    S1 = S1.sort_values(by='Date').reset_index(drop=True)
    group_id = (S1['Date'].diff().dt.days.fillna(0) >= 2).cumsum()
    start_dates = S1.groupby(group_id)['Date'].transform('min')
    end_dates = S1.groupby(group_id)['Date'].transform('max')
    S1['Trip'] = np.where(
        start_dates != end_dates,
        start_dates.dt.strftime('%Y-%m-%d') + ' - ' + end_dates.dt.strftime('%Y-%m-%d'),
        '',
    )
    return S1


def preprocess_wishlist(fileloc):
    S1 = read_table(fileloc)
    if 'Resort ID' not in S1.columns:
        S1['Resort ID'] = pd.NA
    S1['Resort2'] = S1['Resort'].str.strip() + ', ' + S1['Region'].str.strip()
    return S1


def append_log_entry(fileloc, date, resort, region, with_who, notes='', resort_id=None):
    """Append a row to the detail log and return the updated raw dataframe."""
    existing = read_table(fileloc)
    for col in RAW_LOG_COLUMNS:
        if col not in existing.columns:
            existing[col] = pd.NA

    new_row = pd.DataFrame([{
        'Date': pd.to_datetime(date),
        'Resort': str(resort).strip(),
        'Region': str(region).strip(),
        'With': str(with_who).strip(),
        'Notes': (notes or '').strip(),
        'Resort ID': resort_id,
    }])
    updated = pd.concat([existing[RAW_LOG_COLUMNS], new_row], ignore_index=True)
    write_table(updated, fileloc)
    return updated


def delete_log_entry(fileloc, entry_number):
    """Delete one row by its one-based position in the source log."""
    return delete_table_entry(fileloc, entry_number)


def append_wishlist_entry(fileloc, resort, region, resort_id=None):
    """Append a resort to the two-column wishlist parquet file."""
    existing = read_table(fileloc)
    columns = ['Resort', 'Region', 'Resort ID']
    for column in columns:
        if column not in existing.columns:
            existing[column] = pd.NA
    row = pd.DataFrame([{
        'Resort': str(resort).strip(),
        'Region': str(region).strip(),
        'Resort ID': resort_id,
    }])
    updated = pd.concat([existing[columns], row], ignore_index=True)
    write_table(updated, fileloc)
    return updated


def delete_table_entry(fileloc, entry_number):
    """Delete one row by its one-based position in a parquet table."""
    existing = read_table(fileloc)
    position = int(entry_number) - 1
    if position < 0 or position >= len(existing):
        raise IndexError('Selected log entry no longer exists.')
    updated = existing.drop(existing.index[position]).reset_index(drop=True)
    write_table(updated, fileloc)
    return updated


def clear_shapefile_cache():
    """Clear in-memory geodata after replacing the resort dataset."""
    _SHAPEFILE_CACHE.clear()


def get_shapefile(
    shploc,
    worldloc='Data/ne_10m_admin_1_states_provinces.parquet',
    force_refresh=False,
    write_operating=True,
):
    """
    Load downhill resort centroids with state/province codes.

    Prefer a precomputed GeoParquet (ski_areas_centroids.parquet). If a raw
    ski_areas file is passed, rebuild centroids via spatial join with World.
    """
    if not force_refresh and shploc in _SHAPEFILE_CACHE:
        return _SHAPEFILE_CACHE[shploc].copy()

    shp0 = read_geodata(shploc)
    if 'name' in shp0.columns and 'Resort' not in shp0.columns:
        shp0 = shp0.rename(columns={'name': 'Resort'})
    if 'id' in shp0.columns and 'Resort' in shp0.columns:
        if 'ResortOriginal' not in shp0.columns:
            shp0['ResortOriginal'] = shp0['Resort']
        display_names = shp0['id'].astype(str).map(RESORT_DISPLAY_NAMES_BY_SOURCE_ID)
        shp0['Resort'] = display_names.fillna(shp0['ResortOriginal'])

    # Precomputed centroids already have Resort + code_hasc
    if 'Resort' in shp0.columns and 'code_hasc' in shp0.columns:
        shp3 = shp0.copy()
        if 'activities' in shp3.columns:
            # Keep downhill-only if activities present
            shp3 = shp3[shp3['activities'].astype(str).str.contains('downhill', na=False)].copy()
        _SHAPEFILE_CACHE[shploc] = shp3
        return shp3.copy()

    # Raw ski areas path: rename, filter downhill, spatial-join World, centroid
    if 'activities' in shp0.columns:
        act = shp0['activities']
        if act.dtype == object and act.map(lambda x: isinstance(x, (list, tuple, np.ndarray))).any():
            activities2 = act.map(
                lambda a: ', '.join(map(str, a.tolist() if hasattr(a, 'tolist') else a))
                if a is not None and not (isinstance(a, float) and np.isnan(a)) else ''
            )
        else:
            activities2 = act.astype(str)
        shp1 = shp0[activities2.str.contains('downhill', na=False)].copy()
    else:
        shp1 = shp0.copy()

    World2 = read_geodata(worldloc)
    if 'code_hasc' not in World2.columns:
        raise ValueError(f'World file missing code_hasc: {worldloc}')
    World2 = World2[['code_hasc', 'geometry']]

    shp2 = shp1.sjoin(World2, how='left').drop(columns='index_right', errors='ignore')
    OriginalCRS = shp2.crs
    shp3 = shp2.copy().to_crs('EPSG:32610')
    shp3 = shp3.set_geometry(shp3.geometry.centroid).to_crs(OriginalCRS)
    shp3 = shp3.drop_duplicates(subset=['id'], keep='first')

    operating = shp3[shp3['status'] == 'operating']
    if write_operating:
        try:
            operating.to_parquet(
                'Data/All_Operating_Resorts.parquet', index=False, compression='zstd'
            )
        except OSError:
            pass

    _SHAPEFILE_CACHE[shploc] = shp3
    return shp3.copy()


def merge_ski_df_gdf(df, gdf):
    if 'ResortKey' in gdf.columns and 'Resort ID' in df.columns:
        keyed_df = df[df['Resort ID'].notna()].copy()
        legacy_df = df[df['Resort ID'].isna()].drop(columns=['Resort ID'], errors='ignore')
        pieces = []
        if not keyed_df.empty:
            keyed_df = keyed_df.drop(columns=['Resort', 'Region', 'Resort2'], errors='ignore')
            keyed = gdf.merge(keyed_df, left_on='ResortKey', right_on='Resort ID', how='inner')
            keyed['Region'] = keyed['code_hasc'].map(region_from_code_hasc)
            keyed['Resort2'] = keyed['Resort'].astype(str).str.strip() + ', ' + keyed['Region'].astype(str).str.strip()
            pieces.append(keyed)
        if not legacy_df.empty:
            # Vectorized legacy matching avoids scanning every resort in Python
            # once for each log/wishlist row during startup.
            map_lookup = gdf[['id', 'Resort', 'code_hasc']].copy()
            if 'ResortOriginal' in gdf.columns:
                original_lookup = gdf[['id', 'ResortOriginal', 'code_hasc']].rename(
                    columns={'ResortOriginal': 'Resort'}
                )
                map_lookup = pd.concat([map_lookup, original_lookup], ignore_index=True)
            map_lookup['_join_name'] = map_lookup['Resort'].astype('string').str.strip().str.casefold()
            map_lookup['_join_region'] = (
                map_lookup['code_hasc'].astype('string').str.rsplit('.', n=1).str[-1]
                .fillna('').str.strip().str.casefold()
            )
            map_lookup = map_lookup.drop_duplicates(['id', '_join_name', '_join_region'])

            legacy_rows = legacy_df.copy()
            legacy_rows['_legacy_row'] = np.arange(len(legacy_rows))
            legacy_rows['_join_name'] = legacy_rows['Resort'].astype('string').str.strip().str.casefold()
            legacy_rows['_join_region'] = legacy_rows['Region'].astype('string').fillna('').str.strip().str.casefold()
            legacy_values = legacy_rows.drop(
                columns=['Resort', 'Region', 'Resort2', 'geometry'], errors='ignore'
            )

            region_counts = map_lookup.groupby(['_join_name', '_join_region'])['id'].transform('nunique')
            regional_lookup = map_lookup[region_counts == 1].drop_duplicates(
                ['_join_name', '_join_region']
            )
            regional = regional_lookup.merge(
                legacy_values, on=['_join_name', '_join_region'], how='inner'
            )
            matched_rows = set(regional['_legacy_row'])

            remaining = legacy_values[~legacy_values['_legacy_row'].isin(matched_rows)]
            name_counts = map_lookup.groupby('_join_name')['id'].transform('nunique')
            unique_name_lookup = map_lookup[name_counts == 1].drop_duplicates('_join_name')
            by_name = unique_name_lookup.merge(remaining, on='_join_name', how='inner')

            legacy = pd.concat([regional, by_name], ignore_index=True, sort=False)
            if not legacy.empty:
                legacy = legacy.drop(columns=[
                    'Resort', 'code_hasc', '_legacy_row', '_join_name', '_join_region'
                ], errors='ignore')
                legacy = gdf.merge(legacy, on='id', how='inner')
                geometry_name = gdf.geometry.name
                if geometry_name not in legacy.columns:
                    geometry_by_id = (
                        gdf.drop_duplicates('id').set_index('id')[geometry_name]
                    )
                    legacy[geometry_name] = legacy['id'].map(geometry_by_id)
                legacy = gpd.GeoDataFrame(legacy, geometry=geometry_name, crs=gdf.crs)
                legacy['Region'] = legacy['code_hasc'].map(region_from_code_hasc)
                legacy['Resort2'] = (
                    legacy['Resort'].astype(str).str.strip()
                    + ', ' + legacy['Region'].astype(str).str.strip()
                )
                pieces.append(legacy)
        if pieces:
            S1 = pd.concat(pieces, ignore_index=True, sort=False)
            S1 = gpd.GeoDataFrame(S1, geometry=gdf.geometry.name, crs=gdf.crs)
        else:
            # Keep log fields available to filters and charts even with no matches.
            S1 = gdf.iloc[0:0].copy()
            for column in df.columns.difference(S1.columns):
                S1[column] = df[column].iloc[0:0]
    else:
        S1 = gdf.merge(df, on='Resort', how='inner')
        S1 = gpd.GeoDataFrame(S1, geometry=gdf.geometry.name, crs=gdf.crs)
    if 'Resort ID' in df.columns and 'Resort ID' in S1.columns:
        matched_ids = set(S1['Resort ID'].dropna())
        matched_names = set(S1['Resort'].dropna())
        drops = df[~df['Resort ID'].isin(matched_ids) & ~df['Resort'].isin(matched_names)]
    else:
        drops = df[~df['Resort'].isin(S1['Resort'])]
    return S1, drops


def str_search_shapefile(gdf, ResortName):
    lowerRN = ResortName.lower()
    mask = gdf['Resort'].str.lower().str.contains(lowerRN, na=False)
    return gdf.loc[mask].copy()


def _explode_with(df):
    """Non-mutating explode of comma-separated With names."""
    work = df.copy()
    work['With'] = work['With'].astype('string').str.split(', ')
    return work.explode('With')


def ski_stats(df, metric):
    """Compute only the requested summary table (avoids building all aggregates)."""
    tmp = df.drop(columns=['geometry'], errors='ignore')

    if metric == 'Detail_Log':
        cols = [
            c for c in [
                'Date', 'Season', 'Resort', 'Resort ID', 'Region', 'code_hasc',
                'With', 'Notes', 'Trip',
            ]
            if c in tmp.columns
        ]
        out = tmp[cols].copy().sort_values(by='Date', ascending=False).reset_index(drop=True)
        return out

    if metric == 'Wishlist':
        cols = [column for column in ['Resort', 'Region', 'Resort ID'] if column in tmp.columns]
        out = tmp[cols].copy()
        if 'Region' in out.columns:
            out['Region'] = out['Region'].fillna('Unknown').replace('', 'Unknown')
            sort_columns = ['Region', 'Resort'] if 'Resort' in out.columns else ['Region']
            out = out.sort_values(sort_columns, kind='stable')
        return out.reset_index(drop=True)

    if metric == 'Agg_by_Resort':
        resort_group = ['id', 'Resort'] if 'id' in tmp.columns else ['Resort']
        grouped = tmp.groupby(resort_group, sort=True, observed=True)
        out = grouped.agg(
            first=('Date', 'min'),
            last=('Date', 'max'),
            count=('Date', 'nunique'),
            dates=('Date', lambda values: values.dt.date.unique().tolist()),
        )

        # Only explode the small partner-name column. Exploding the complete
        # log duplicates every other column and geometry-adjacent metadata.
        people = tmp[resort_group + ['With']].copy()
        people['_person'] = people.pop('With').astype('string').str.split(', ')
        people = people.explode('_person')
        people['_person'] = people['_person'].str.strip()
        people = people[people['_person'].notna() & people['_person'].ne('')]
        partner_stats = people.groupby(resort_group, sort=True, observed=True)['_person'].agg(
            numWith='nunique',
            With=lambda values: values.unique().tolist(),
        )
        out = out.join(partner_stats)
        out['numWith'] = out['numWith'].fillna(0).astype('int64')
        out['With'] = out['With'].map(lambda value: value if isinstance(value, list) else [])
        return out.reset_index()

    work = _explode_with(tmp)

    if metric == 'Agg_Summary':
        def unique_count(column):
            return int(work[column].dropna().nunique()) if column in work.columns else 0

        def date_text(value):
            return value.strftime('%Y-%m-%d') if pd.notna(value) else 'No data'

        dates = (
            work['Date'].dropna().drop_duplicates().sort_values()
            if 'Date' in work.columns else pd.Series(dtype='datetime64[ns]')
        )
        trip_count = int((dates.diff().dt.days.fillna(0) >= 2).sum()) if len(dates) else 0
        if len(dates):
            trip_count += 1

        summary = [
            ('First ski date', date_text(work['Date'].min()) if 'Date' in work else 'No data'),
            ('Most recent ski date', date_text(work['Date'].max()) if 'Date' in work else 'No data'),
            ('Total ski days', unique_count('Date')),
            ('Seasons', unique_count('Season')),
            ('Resorts visited', unique_count('Resort')),
            ('States/provinces visited', unique_count('code_hasc')),
            ('Ski partners', unique_count('With')),
            ('Number of trips', trip_count),
        ]

        resort_days = (
            work.dropna(subset=['Resort', 'Date'])
            .groupby('Resort')['Date'].nunique()
        )
        if not resort_days.empty:
            most_days = resort_days.max()
            top_resorts = sorted(resort_days[resort_days == most_days].index.astype(str))
            most_visited_resort = f"{', '.join(top_resorts)} — {int(most_days)} days"
        else:
            most_visited_resort = 'No data'
        summary.append(('Most-visited resort', most_visited_resort))

        high_value = low_value = 'No data'
        if {'Resort', 'Total elevation (ft)'}.issubset(work.columns):
            visited_elevation = (
                work[['Resort', 'Total elevation (ft)']]
                .dropna(subset=['Resort', 'Total elevation (ft)'])
                .drop_duplicates('Resort')
            )
            if not visited_elevation.empty:
                high = visited_elevation.sort_values(
                    ['Total elevation (ft)', 'Resort'], ascending=[False, True]
                ).iloc[0]
                low = visited_elevation.sort_values(
                    ['Total elevation (ft)', 'Resort'], ascending=[True, True]
                ).iloc[0]
                high_value = f"{high['Resort']} — {high['Total elevation (ft)']:,.0f} ft"
                low_value = f"{low['Resort']} — {low['Total elevation (ft)']:,.0f} ft"
        summary.extend([
            ('Highest-elevation resort visited', high_value),
            ('Lowest-elevation resort visited', low_value),
        ])

        partner_days = (
            work.dropna(subset=['With', 'Date'])
            .assign(With=lambda x: x['With'].astype('string').str.strip())
            .loc[lambda x: x['With'].ne('')]
            .groupby('With')['Date'].nunique()
        )
        if not partner_days.empty:
            most_days = partner_days.max()
            top_partners = sorted(partner_days[partner_days == most_days].index.astype(str))
            partner_value = f"{', '.join(top_partners)} — {int(most_days)} days"
        else:
            partner_value = 'No data'
        summary.append(('Most days skiing together', partner_value))

        state_days = (
            work.dropna(subset=['code_hasc', 'Date'])
            .groupby('code_hasc')['Date'].nunique()
        )
        if not state_days.empty:
            most_days = state_days.max()
            top_states = sorted(state_days[state_days == most_days].index.astype(str))
            state_value = f"{', '.join(top_states)} — {int(most_days)} days"
        else:
            state_value = 'No data'
        summary.append(('Most-visited state/province', state_value))

        out = pd.DataFrame(summary, columns=['Metric', 'Value'])
        # The Value column intentionally mixes dates, counts, and descriptions.
        # Normalize to strings so AG Grid does not infer a numeric/date type
        # from the first row and leave other statistic cells visually empty.
        out['Value'] = out['Value'].map(str)
        return out

    def _list_unique(s):
        return s.dropna().unique().tolist()

    if metric == 'Agg_by_State':
        out = work.groupby('code_hasc').agg(
            first=('Date', 'min'),
            last=('Date', 'max'),
            count=('Date', 'nunique'),
            Resorts=('Resort', _list_unique),
            nResorts=('Resort', 'nunique'),
            dates=('Date', lambda x: x.dt.date.unique().tolist()),
            numWith=('With', lambda x: x.dropna().nunique()),
            With=('With', _list_unique),
        )
    elif metric == 'Agg_by_Season':
        out = work.groupby('Season').agg(
            first=('Date', 'min'),
            last=('Date', 'max'),
            count=('Date', 'nunique'),
            States=('code_hasc', _list_unique),
            nStates=('code_hasc', 'nunique'),
            Resorts=('Resort', _list_unique),
            nResorts=('Resort', 'nunique'),
            dates=('Date', lambda x: x.dt.date.unique().tolist()),
            numWith=('With', lambda x: x.dropna().nunique()),
            With=('With', _list_unique),
        )
    elif metric == 'Agg_by_Trip':
        out = work[work['Trip'] != ''].groupby('Trip').agg(
            first=('Date', 'min'),
            last=('Date', 'max'),
            count=('Date', 'nunique'),
            States=('code_hasc', _list_unique),
            nStates=('code_hasc', 'nunique'),
            Resorts=('Resort', _list_unique),
            nResorts=('Resort', 'nunique'),
            dates=('Date', lambda x: x.dt.date.unique().tolist()),
            numWith=('With', lambda x: x.dropna().nunique()),
            With=('With', _list_unique),
        )
    elif metric == 'Agg_by_person':
        work['With'] = work['With'].astype('string').str.strip()
        work = work[work['With'].notna() & work['With'].ne('')]
        out = work.groupby('With').agg(
            first=('Date', 'min'),
            last=('Date', 'max'),
            count=('Date', 'nunique'),
            Resorts=('Resort', _list_unique),
            nResorts=('Resort', 'nunique'),
            dates=('Date', lambda x: x.dt.date.unique().tolist()),
        )
    else:
        print('Error in ski_stats selection metric')
        out = work

    return out.reset_index()


def list_from_df_col(df, colname):
    return sorted(df[colname].dropna().unique().tolist())


def list_from_df_with(df):
    with_series = df['With'].dropna().astype(str).str.split(', ')
    names = with_series.explode().str.strip().dropna()
    names = names[names != '']
    return sorted(names.unique().tolist())


def search_with(df, name):
    """Filter rows where With contains name (case-insensitive). Does not mutate df."""
    if not name:
        return df
    mask = df['With'].astype('string').str.lower().str.contains(name.lower(), na=False)
    return df.loc[mask].copy()


def region_from_code_hasc(code_hasc):
    """Turn 'US.CO' / 'CA.BC' into 'CO' / 'BC' for the Region column."""
    if code_hasc is None or (isinstance(code_hasc, float) and np.isnan(code_hasc)):
        return ''
    text = str(code_hasc)
    return text.split('.')[-1] if '.' in text else text


def ski_histogram(df, metric):
    # Load charting libraries only when the user opens Graph.
    import plotly.express as px
    import plotly.graph_objects as go

    if metric == 'Wishlist':
        if df.empty or 'Resort' not in df.columns:
            return go.Figure().update_layout(title='Wishlist by State/Province/Country')
        wishlist = df.copy()
        if 'Region' not in wishlist.columns:
            wishlist['Region'] = 'Unknown'
        wishlist['Region'] = wishlist['Region'].fillna('Unknown').astype(str).replace('', 'Unknown')
        if '_RegionOrder' in wishlist.columns:
            ordered = wishlist[['Region', '_RegionOrder']].drop_duplicates().sort_values(
                ['_RegionOrder', 'Region'], kind='stable'
            )
            region_order = ordered['Region'].tolist()
        else:
            region_order = sorted(wishlist['Region'].dropna().unique().tolist())
        counts = (
            wishlist.groupby(['Region', 'Resort'], as_index=False, dropna=False)
            .size().rename(columns={'size': 'Wishlist entries'})
        )
        figure = px.bar(
            counts,
            x='Region',
            y='Wishlist entries',
            color='Resort',
            title='Wishlist by State/Province/Country',
            barmode='stack',
            labels={'Region': 'State/Province/Country'},
            category_orders={
                'Region': region_order,
                'Resort': sorted(wishlist['Resort'].dropna().astype(str).unique()),
            },
            custom_data=['Wishlist entries'],
        )
        figure.update_traces(hovertemplate=(
            '<b>Resort:</b> %{fullData.name}'
            '<br><b>State/Province/Country:</b> %{x}'
            '<br><b>Wishlist entries:</b> %{customdata[0]}'
            '<extra></extra>'
        ))
        figure.update_layout(hovermode='closest')
        return figure

    def stacked_by_category(source, category, title, category_sort):
        rows = source.dropna(subset=[category, 'Resort'])
        counts = (
            rows.groupby([category, 'Resort'], observed=True).size()
            .rename('Entries').reset_index()
        )
        if counts.empty:
            return go.Figure().update_layout(title=title)

        if category_sort == 'total_desc':
            category_totals = counts.groupby(category, sort=False)['Entries'].sum()
            categories = category_totals.sort_values(
                ascending=False, kind='stable'
            ).index.tolist()
        else:
            categories = sorted(counts[category].drop_duplicates().tolist())
        resort_order = counts.groupby('Resort', sort=False)['Entries'].sum().sort_values(
            ascending=False, kind='stable'
        ).index.astype(str).tolist()
        category_labels = [str(value) for value in categories]
        label_by_category = {value: str(value) for value in categories}
        counts['_category_label'] = counts[category].map(label_by_category)
        axis_label = {
            'code_hasc': 'State/Province',
            'Season': 'Season',
            'Trip': 'Trip',
        }.get(category, category)
        figure = px.bar(
            counts,
            x='_category_label',
            y='Entries',
            color='Resort',
            barmode='stack',
            title=title,
            custom_data=['Entries'],
            category_orders={
                '_category_label': category_labels,
                'Resort': resort_order,
            },
            labels={'_category_label': axis_label, 'Entries': 'Log entries'},
        )
        figure.update_traces(hovertemplate=(
            '<b>Resort:</b> %{fullData.name}'
            '<br><b>Category:</b> %{x}'
            '<br><b>Entries:</b> %{customdata[0]}'
            '<extra></extra>'
        ))
        figure.update_layout(hovermode='closest')
        return figure

    if metric in ('Agg_by_Resort', 'Agg_Summary', 'Detail_Log'):
        return px.histogram(
            df, x='Resort', nbins=40, title='Resort Histogram'
        ).update_xaxes(categoryorder='total descending')
    if metric == 'Agg_by_State':
        return stacked_by_category(df, 'code_hasc', 'State/Province Histogram', 'total_desc')
    if metric == 'Agg_by_Season':
        return stacked_by_category(df, 'Season', 'Season Histogram', 'ascending')
    if metric == 'Agg_by_Trip':
        trip_names = df['Trip'].astype('string').str.strip()
        dff = df[df['Trip'].notna() & trip_names.ne('')]
        return stacked_by_category(dff, 'Trip', 'Trip Histogram', 'ascending')
    if metric == 'Agg_by_person':
        people = ski_stats(df, 'Agg_by_person').reset_index(drop=True)
        return px.bar(
            people.sort_values('count', ascending=False),
            x='With', y='count', title='Ski Days by Person',
            labels={'With': 'Person', 'count': 'Ski days'},
        )
    return px.histogram(df, x='Resort', title='Resort Histogram')
