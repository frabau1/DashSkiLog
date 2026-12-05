#!/usr/bin/env python
# coding: utf-8

import base64
from datetime import datetime, timezone

import pandas as pd
import os
import json
import pycountry
from flask import jsonify
from flask import request
from urllib.parse import urlencode
from dash import Dash, html, dcc, callback, Output, Input, State, no_update, ctx
import dash_ag_grid as dag
import dash_bootstrap_components as dbc
import dash_leaflet as dl

import ski_stats as ss
from data_refresh import refresh_dataset
from initialize_data import initialize_data
from ski_to_travstats import export_ski_history

RAWLOC = 'Data/Detail_Log.parquet'
SHPLOC = 'Data/ski_areas_centroids.parquet'
WISHLOC = 'Data/WishList.parquet'
ADD_ENTRY_PASSWORD = os.environ.get('ADD_ENTRY_PASSWORD')

MAP_OVERLAY_FIELDS = [
    'id', 'Resort', 'ResortKey', 'status', 'Total elevation (ft)', 'geometry',
]
MAP_LAYER_COLORS = {
    'visited': '#1948dc',
    'wishlist': 'red',
    'operating': 'orange',
    'abandoned': 'black',
    'proposed': 'hotpink',
}

METRIC_VALUES = [
    'Agg_by_Resort', 'Agg_by_State', 'Agg_by_Season',
    'Agg_by_person', 'Agg_by_Trip', 'Wishlist', 'Detail_Log', 'Agg_Summary',
]
METRIC_LABELS = {
    metric: metric.replace('_', ' ').replace('person', 'Person')
    for metric in METRIC_VALUES
}
METRIC_OPTIONS = [
    {'label': METRIC_LABELS[metric], 'value': metric}
    for metric in METRIC_VALUES
]
def load_app_data(reuse_resort_catalog=False):
    """Load log/wishlist data, reusing static resort metadata when possible."""
    df1 = ss.preprocess(RAWLOC)
    dfw = ss.preprocess_wishlist(WISHLOC)
    if reuse_resort_catalog and 'DATA' in globals():
        gdf1 = DATA['gdf1'].copy()
        resort_lookup = DATA['resort_lookup']
        resort_by_key = DATA['resort_by_key']
    else:
        gdf1 = ss.get_shapefile(SHPLOC)
        with open('Data/resort_elevations.json', encoding='utf-8') as f:
            elevation_by_id = json.load(f)
        gdf1['Total elevation (ft)'] = (
            pd.to_numeric(gdf1['id'].astype(str).map(elevation_by_id), errors='coerce')
            .mul(3.28084)
            .round()
            .astype('Int64')
        )
        resort_lookup = []
        resort_by_key = {}
    if 'ResortKey' not in gdf1.columns:
        gdf1['ResortKey'] = pd.NA
    S1, _drops = ss.merge_ski_df_gdf(df1, gdf1)
    W1, _drops2 = ss.merge_ski_df_gdf(dfw, gdf1)
    W1 = W1.copy()
    W1['Value'] = 2
    if not reuse_resort_catalog or 'DATA' not in globals():
        for row in gdf1[['id', 'Resort', 'ResortKey', 'status', 'code_hasc', 'geometry']].drop_duplicates(
            subset=['id']
        ).itertuples(index=False):
            region = ss.region_from_code_hasc(row.code_hasc)
            resort_id = None if pd.isna(row.ResortKey) else str(row.ResortKey)
            selector_value = resort_id or f'legacy:{row.id}'
            resort_by_key[selector_value] = {
                'Resort': row.Resort,
                'Region': region,
                'Resort ID': resort_id,
                'feature_id': str(row.id),
                'latitude': float(row.geometry.y),
                'longitude': float(row.geometry.x),
            }
            label = f'{row.Resort} ({region})' if region else str(row.Resort)
            resort_lookup.append((label.casefold(), label, selector_value, row.status == 'operating'))
        resort_lookup.sort(key=lambda item: item[0])
    return {
        'df1': df1,
        'dfw': dfw,
        'gdf1': gdf1,
        'S1': S1,
        'W1': W1,
        'with_options': ss.list_from_df_with(df1),
        'resort_lookup': resort_lookup,
        'resort_by_key': resort_by_key,
    }


# Set up a fresh checkout before the app reads its local data.
initialize_data()
DATA = load_app_data()


def _set_elevation_bounds():
    """Refresh slider bounds after the resort catalog changes."""
    global ELEVATION_VALUES, ELEVATION_MIN, ELEVATION_MAX
    ELEVATION_VALUES = DATA['gdf1'].loc[
        DATA['gdf1']['status'] == 'operating', 'Total elevation (ft)'
    ].dropna()
    ELEVATION_MIN = int(ELEVATION_VALUES.min()) if not ELEVATION_VALUES.empty else 0
    ELEVATION_MAX = int(ELEVATION_VALUES.max()) if not ELEVATION_VALUES.empty else 1


_set_elevation_bounds()


def refresh_app_data(reuse_resort_catalog=True):
    """Reload shared log data and replace the app's cached frame set."""
    refreshed = load_app_data(reuse_resort_catalog=reuse_resort_catalog)
    DATA.clear()
    DATA.update(refreshed)
    if not reuse_resort_catalog:
        _set_elevation_bounds()
    return DATA


def display_resort_aliases(frame):
    """Use curated English resort labels in tables while retaining raw archive values."""
    result = frame.copy()
    resorts = DATA['gdf1']
    if 'Resort' not in result.columns or 'ResortOriginal' not in resorts.columns:
        return result
    original_names = result['Resort'].astype('string[python]')
    name_rows = resorts.dropna(subset=['ResortOriginal']).drop_duplicates('ResortOriginal')
    name_lookup = dict(zip(
        name_rows['ResortOriginal'].astype(str), name_rows['Resort'].astype(str)
    ))
    display_names = original_names.map(name_lookup).astype('string[python]')
    if 'Resort ID' in result.columns and 'ResortKey' in resorts.columns:
        key_rows = resorts.dropna(subset=['ResortKey']).copy()
        key_rows['_display_key'] = key_rows['ResortKey'].astype(str)
        key_rows = key_rows.drop_duplicates('_display_key')
        key_lookup = dict(zip(key_rows['_display_key'], key_rows['Resort'].astype(str)))
        by_key = result['Resort ID'].astype('string[python]').map(key_lookup)
        display_names = by_key.astype('string[python]').combine_first(display_names)
    result['Resort'] = display_names.combine_first(original_names)
    return result


def wishlist_graph_data():
    """Group US resorts by state, Canadian resorts by province, others by country."""
    wishlist = DATA['dfw'].copy()
    metadata = DATA['W1']
    key_to_hasc = {}
    name_to_hasc = {}
    if 'code_hasc' in metadata.columns:
        if 'Resort ID' in metadata.columns:
            keyed = metadata.dropna(subset=['Resort ID', 'code_hasc'])
            key_to_hasc = dict(zip(keyed['Resort ID'].astype(str), keyed['code_hasc'].astype(str)))
        name_column = 'ResortOriginal' if 'ResortOriginal' in metadata.columns else 'Resort'
        named = metadata.dropna(subset=[name_column, 'code_hasc'])
        name_counts = named.groupby(name_column)['code_hasc'].nunique()
        unique_names = name_counts[name_counts == 1].index
        named = named[named[name_column].isin(unique_names)].drop_duplicates(name_column)
        name_to_hasc = dict(zip(named[name_column].astype(str), named['code_hasc'].astype(str)))

    def group_label(region, hasc):
        code = '' if hasc is None or pd.isna(hasc) else str(hasc).strip()
        if '.' in code:
            country_code, subdivision_code = code.split('.', 1)
            country_code = country_code.upper()
            if country_code in ('US', 'CA'):
                subdivision = pycountry.subdivisions.get(
                    code=f'{country_code}-{subdivision_code.upper()}'
                )
                if subdivision:
                    return subdivision.name, 0 if country_code == 'US' else 1
            country = pycountry.countries.get(alpha_2=country_code)
            if country:
                return country.name, 2

        text = '' if region is None or pd.isna(region) else str(region).strip()
        if text:
            for country_code in ('US', 'CA'):
                subdivision = pycountry.subdivisions.get(
                    code=f'{country_code}-{text.upper()}'
                )
                if subdivision:
                    return subdivision.name, 0 if country_code == 'US' else 1
            country = pycountry.countries.get(alpha_2=text.upper())
            if country:
                return country.name, 2
            return text, 2
        return 'Unknown', 2

    if 'Resort ID' in wishlist.columns:
        hasc_values = [
            key_to_hasc.get(str(value)) if value is not None and not pd.isna(value) else None
            for value in wishlist['Resort ID']
        ]
    else:
        hasc_values = [None] * len(wishlist)
    if 'Resort' in wishlist.columns:
        original_names = wishlist['Resort'].astype(str)
        hasc_values = [
            hasc or name_to_hasc.get(name)
            for hasc, name in zip(hasc_values, original_names)
        ]
    regions = wishlist['Region'] if 'Region' in wishlist.columns else pd.Series(index=wishlist.index, dtype='object')
    groups = [
        group_label(region, hasc) for region, hasc in zip(regions, hasc_values)
    ]
    wishlist['Region'] = [group[0] for group in groups]
    wishlist['_RegionOrder'] = [group[1] for group in groups]
    return display_resort_aliases(wishlist)


def search_resort_options(search_value, operating_only=False):
    """Return a small result page instead of embedding thousands of options in the layout."""
    query = (search_value or '').strip().casefold()
    if not query:
        return []
    options = []
    for search_key, label, value, operating in DATA['resort_lookup']:
        if (not operating_only or operating) and query in search_key:
            options.append({'label': label, 'value': value})
            if len(options) >= 50:
                break
    return options


app = Dash(
    __name__, title='Ski Log', external_stylesheets=[dbc.themes.FLATLY],
    suppress_callback_exceptions=True,
)


@app.server.get('/map-layer/<layer_name>')
def map_layer(layer_name):
    """Serve optional map overlays only when a user enables them."""
    if layer_name == 'empty':
        return jsonify({'type': 'FeatureCollection', 'features': []})
    if layer_name == 'wishlist':
        layer = DATA['W1']
    elif layer_name == 'all-resorts':
        with_name = request.args.get('with') or None
        active_logs = ss.search_with(DATA['S1'], with_name)
        logged_ids = set(active_logs['id'].dropna())
        wishlist_ids = set(DATA['W1']['id'].dropna())
        layer = DATA['gdf1']
        layer = layer[layer['status'].astype(str).str.contains('operating', na=False)]
        layer = layer[~layer['id'].isin(logged_ids | wishlist_ids)]
    elif layer_name == 'abandoned-closed':
        statuses = DATA['gdf1']['status'].astype('string').str.casefold()
        layer = DATA['gdf1'][statuses.isin({'abandoned', 'closed'})]
    elif layer_name == 'proposed':
        statuses = DATA['gdf1']['status'].astype('string').str.casefold()
        layer = DATA['gdf1'][statuses.eq('proposed')]
    else:
        return jsonify({'error': 'Unknown map layer'}), 404
    layer = layer[MAP_OVERLAY_FIELDS]
    return app.server.response_class(layer.to_json(), mimetype='application/geo+json')


@callback(
    Output('map-layer-operating', 'url'),
    Output('map-layer-abandoned', 'url'),
    Output('map-layer-proposed', 'url'),
    Input('map-layers-control', 'overlays'),
    Input('id_Dropdown', 'value'),
)
def load_selected_map_layers(selected_layers, with_name):
    selected = set(selected_layers or [])
    empty_url = '/map-layer/empty'
    return (
        '/map-layer/all-resorts?' + urlencode({'with': with_name or ''})
        if 'Operating Resorts' in selected else empty_url,
        '/map-layer/abandoned-closed'
        if 'Abandoned / Closed Resorts' in selected else empty_url,
        '/map-layer/proposed' if 'Proposed Resorts' in selected else empty_url,
    )


@app.server.post('/wishlist/add-from-map')
def add_wishlist_from_map():
    payload = request.get_json(silent=True) or {}
    if not ADD_ENTRY_PASSWORD or payload.get('password') != ADD_ENTRY_PASSWORD:
        return jsonify({'error': 'Incorrect password.'}), 403

    resort_id = str(payload.get('resortId') or '').strip() or None
    resort_info = DATA['resort_by_key'].get(resort_id) if resort_id else None
    if resort_info is None:
        feature_id = payload.get('featureId')
        matches = (
            DATA['gdf1'][DATA['gdf1']['id'].astype(str) == str(feature_id)]
            if feature_id else DATA['gdf1'].iloc[0:0]
        )
        if matches.empty:
            return jsonify({'error': 'Unknown resort.'}), 400
        row = matches.iloc[0]
        resort_info = {
            'Resort': row['Resort'],
            'Region': ss.region_from_code_hasc(row['code_hasc']),
            'Resort ID': None if pd.isna(row['ResortKey']) else str(row['ResortKey']),
        }
        resort_id = resort_info['Resort ID']
    resort = str(resort_info['Resort']).strip()
    region = resort_info['Region']
    existing = ss.read_table(WISHLOC)
    if resort_id and 'Resort ID' in existing.columns and existing['Resort ID'].astype('string').eq(resort_id).any():
        return jsonify({'error': f'{resort} is already on the wishlist.'}), 409
    if not resort_id and (
        existing['Resort'].astype(str).str.casefold().eq(resort.casefold())
        & existing['Region'].astype(str).str.casefold().eq(str(region).casefold())
    ).any():
        return jsonify({'error': f'{resort} is already on the wishlist.'}), 409

    try:
        ss.append_wishlist_entry(WISHLOC, resort, region, resort_id=resort_id)
        refresh_app_data()
    except Exception:
        app.logger.exception('Could not add resort from map to wishlist')
        return jsonify({'error': 'Could not update the wishlist.'}), 500
    return jsonify({'message': f'Added {resort} to wishlist.'})

# Keep management controls in the permanent layout so callbacks stay valid across tabs
MANAGE_ENTRIES_PANEL = html.Div(
    id='manage-entries-panel',
    style={'display': 'none'},
    children=[
        html.H4('Add log entry'),
        html.P('New rows are appended to Data/Detail_Log.parquet and the app data reloads.'),
        dbc.Row([
            dbc.Col([
                html.Label('Date'),
                dcc.DatePickerSingle(id='add-date', display_format='YYYY-MM-DD'),
            ], md=3),
            dbc.Col([
                html.Label('Resort'),
                dcc.Dropdown(
                    id='add-resort',
                    options=[],
                    placeholder='Select resort',
                    searchable=True,
                ),
            ], md=9),
        ], className='mb-3 g-2'),
        dbc.Row([
            dbc.Col([
                html.Label('With (select recorded partners)'),
                dcc.Dropdown(
                    id='add-with',
                    options=[{'label': name, 'value': name} for name in DATA['with_options']],
                    value=[], multi=True,
                    placeholder='Type to find previous ski partners',
                    searchable=True, clearable=True,
                ),
                dbc.Input(
                    id='add-with-other', type='text', className='mt-2',
                    placeholder='New name(s), comma-separated',
                ),
            ], md=6),
            dbc.Col([
                html.Label('Notes'),
                dbc.Input(id='add-notes', type='text', placeholder='Optional'),
            ], md=6),
        ], className='mb-3 g-2'),
        dbc.Button('Save entry', id='add-save-btn', color='primary', className='me-2'),
        html.Span(id='add-status', className='align-middle'),
        html.Hr(className='mt-4'),
        html.H4('Log entries'),
        html.P('Select a row to remove it from the log.'),
        dbc.Row([
            dbc.Col(
                dbc.Button('Export log archive (JSON)', id='log-export-btn', color='secondary'),
                width='auto',
            ),
            dbc.Col(
                dcc.Upload(
                    id='log-import-upload',
                    children=dbc.Button('Import log archive (JSON)', color='secondary'),
                    accept='.json,application/json',
                    multiple=False,
                ),
                width='auto',
            ),
            dbc.Col(html.Div(id='log-archive-status', className='pt-2'), width=True),
        ], className='g-2 mb-2 align-items-center'),
        dbc.Button('Remove selected entry', id='remove-entry-btn', color='danger', className='mb-2'),
        html.Span(id='remove-status', className='ms-2 align-middle'),
        dag.AgGrid(
            id='manage-log-grid',
            rowData=[],
            columnDefs=[
                {'field': 'Entry #', 'width': 90},
                {'field': 'Date'},
                {'field': 'Resort'},
                {'field': 'Resort ID'},
                {'field': 'Region'},
                {'field': 'With'},
                {'field': 'Notes'},
            ],
            dashGridOptions={
                'rowSelection': {'mode': 'singleRow'},
                'pagination': True,
                'paginationPageSize': 25,
            },
            style={'height': '500px', 'width': '100%'},
        ),
        html.Hr(className='mt-4'),
        html.H4('Wishlist'),
        dbc.Row([
            dbc.Col([
                html.Label('Add resort to wishlist'),
                dcc.Dropdown(
                    id='wishlist-resort', options=[],
                    placeholder='Select resort', searchable=True,
                ),
            ], md=6),
            dbc.Col([
                html.Label('Region'),
                dbc.Input(id='wishlist-region', type='text', placeholder='e.g. CO'),
            ], md=3),
            dbc.Col([
                html.Label(' '),
                dbc.Button('Add to wishlist', id='wishlist-add-btn', color='primary', className='d-block'),
            ], md=3),
        ], className='mb-2 g-2'),
        html.Div(id='wishlist-status', className='mb-2'),
        html.P('Select a row to remove it from the wishlist.'),
        dbc.Button('Remove selected wishlist resort', id='wishlist-remove-btn', color='danger', className='mb-2'),
        dcc.ConfirmDialog(
            id='wishlist-remove-confirm',
            message='Remove the selected resort from the wishlist?',
            displayed=False,
        ),
        dag.AgGrid(
            id='manage-wishlist-grid',
            rowData=[],
            columnDefs=[
                {'field': 'Entry #', 'width': 90},
                {'field': 'Resort'},
                {'field': 'Resort ID'},
                {'field': 'Region'},
            ],
            dashGridOptions={
                'rowSelection': {'mode': 'singleRow'},
                'pagination': True,
                'paginationPageSize': 25,
            },
            style={'height': '400px', 'width': '100%'},
        ),
        html.Hr(className='mt-4'),
        html.H4('TravStats'),
        html.P('Download ski resorts and visits for TravStats. Import the workbook using '
               'Settings → Import → Spreadsheet in Add only mode.'),
        dbc.Button('Download TravStats workbook', id='travstats-export-btn', color='secondary'),
        html.Div(id='travstats-export-status', className='mt-2', role='status'),
        dcc.Download(id='travstats-export-download'),
        html.Hr(className='mt-4'),
        html.H4('Resort data'),
        html.P([
            'Refresh resort information from ',
            html.A('OpenSkiData', href='https://openskidata.org/#downloads', target='_blank'),
            '. Automated downloads are limited to once per day; the app checks for a new build first.',
        ]),
        dbc.Button('Check for and download latest resort data', id='refresh-dataset-btn', color='secondary'),
        html.Div(id='refresh-dataset-status', className='mt-2'),
    ],
)

app.layout = dbc.Container([
    dcc.Store(id='data-version', data=0),
    dcc.Store(id='add-entry-auth', storage_type='session', data=False),
    dcc.Store(id='map-resort-target'),
    html.Div([
        html.H2('Ski Log', className='app-header-title'),
    ], className='app-header'),
    dbc.Row([
        dbc.Col([
            dbc.Row([
                dbc.Col(html.Label('With', htmlFor='id_Dropdown', className='mb-0 text-nowrap'), width='auto'),
                dbc.Col(
                    dcc.Dropdown(
                        id='id_Dropdown',
                        options=DATA['with_options'],
                        value=None,
                        multi=False,
                        clearable=True,
                    ),
                    width=True,
                ),
            ], align='center', className='g-2'),
        ], md=4),
        dbc.Col([
            dbc.Row([
                dbc.Col(html.Label('View', htmlFor='id_Radio', className='mb-0 text-nowrap'), width='auto'),
                dbc.Col(
                    dcc.RadioItems(
                        options=METRIC_OPTIONS,
                        value='Agg_by_Resort',
                        id='id_Radio',
                        inline=True,
                        inputStyle={'marginRight': '6px'},
                        labelStyle={'display': 'inline-block', 'marginRight': '18px'},
                    ),
                    width=True,
                ),
            ], align='center', className='g-2'),
        ], md=8),
    ], className='mb-2', id='filter-row'),
    html.Hr(),
    dcc.Tabs(id='main_tab_group', value='tab-Table', children=[
        dcc.Tab(label='Table', value='tab-Table'),
        dcc.Tab(label='Graph', value='tab-Graph'),
        dcc.Tab(label='Map', value='tab-Map'),
        dcc.Tab(label='Manage Entries', value='tab-Manage'),
    ]),
    html.Div([
        dbc.Row([
            dbc.Col(
                html.Label('Find a resort in Operating Resorts', htmlFor='map-resort-search', className='mb-0 text-nowrap'),
                width='auto',
            ),
            dbc.Col(
                dcc.Dropdown(
                    id='map-resort-search',
                    options=[],
                    value=None,
                    placeholder='Type a resort name...',
                    searchable=True,
                    clearable=True,
                ),
                width=True,
            ),
        ], align='center', className='g-2'),
        html.Label('Resort elevation range (ft)', className='mt-3'),
        dcc.RangeSlider(
            id='map-elevation-range',
            min=ELEVATION_MIN,
            max=ELEVATION_MAX,
            step=100,
            value=[ELEVATION_MIN, ELEVATION_MAX],
            marks={
                ELEVATION_MIN: f'{ELEVATION_MIN:,}',
                ELEVATION_MAX: f'{ELEVATION_MAX:,}',
            },
            allowCross=False,
            tooltip={'placement': 'bottom', 'always_visible': False},
        ),
        html.Div(id='map-elevation-range-label', className='text-muted small mt-2'),
    ], id='map-elevation-panel', style={'display': 'none'}, className='my-3 px-2'),
    html.Div(id='tabs-content-output', className='mt-3'),
    MANAGE_ENTRIES_PANEL,
    html.Small(
        'Resort data: OpenSkiData / OpenSkiMap.org, © OpenStreetMap contributors (ODbL), '
        'Skimap.org, Who’s On First, and © Mapterhorn.',
        className='d-block text-muted mt-4 mb-3',
    ),
    dcc.ConfirmDialog(
        id='remove-entry-confirm',
        message='Remove the selected entry from the log? This cannot be undone.',
        displayed=False,
    ),
    dcc.Download(id='log-export-download'),
    dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle('Password required')),
        dbc.ModalBody([
            html.P('Enter the password to open Manage Entries.'),
            dbc.Input(
                id='add-entry-password', type='password', autoComplete='current-password',
                placeholder='Password', n_submit=0,
            ),
            html.Div(id='add-entry-password-error', className='text-danger mt-2'),
        ]),
        dbc.ModalFooter(
            dbc.Button('Unlock', id='add-entry-unlock', color='primary', n_clicks=0)
        ),
    ], id='add-entry-password-modal', is_open=False, backdrop='static', keyboard=False),
], fluid=True)


@callback(
    Output('map-resort-search', 'options'),
    Input('map-resort-search', 'search_value'),
    Input('id_Dropdown', 'value'),
)
def update_map_resort_options(search_value, with_name):
    query = (search_value or '').strip().casefold()
    if not query:
        return []
    active_logs = ss.search_with(DATA['S1'], with_name)
    excluded_ids = {
        str(feature_id)
        for feature_id in set(active_logs['id'].dropna()) | set(DATA['W1']['id'].dropna())
    }
    options = []
    for search_key, label, selector_value, operating in DATA['resort_lookup']:
        if not operating or query not in search_key:
            continue
        resort = DATA['resort_by_key'].get(selector_value)
        if resort is None or str(resort['feature_id']) in excluded_ids:
            continue
        options.append({'label': label, 'value': selector_value})
        if len(options) >= 50:
            break
    return options


@callback(
    Output('map-resort-target', 'data'),
    Input('map-resort-search', 'value'),
    prevent_initial_call=True,
)
def focus_map_resort(selector_value):
    if not selector_value:
        return None
    resort = DATA['resort_by_key'].get(selector_value)
    if resort is None:
        return no_update
    return {
        'latitude': resort['latitude'],
        'longitude': resort['longitude'],
        'zoom': 11,
    }


@callback(
    Output('map', 'center'),
    Output('map', 'zoom'),
    Output('map-layers-control', 'overlays'),
    Input('map-resort-target', 'data'),
    State('map-layers-control', 'overlays'),
    prevent_initial_call=True,
)
def center_map_on_search(target, selected_layers):
    if not target:
        return no_update, no_update, no_update
    selected = list(selected_layers or [])
    if 'Operating Resorts' not in selected:
        selected.append('Operating Resorts')
    return [target['latitude'], target['longitude']], target.get('zoom', 11), selected


@callback(
    Output('map-elevation-panel', 'style'),
    Input('main_tab_group', 'value'),
)
def show_map_elevation_filter(selected_tab):
    return {'display': 'block'} if selected_tab == 'tab-Map' else {'display': 'none'}


@callback(
    Output('map-elevation-range-label', 'children'),
    Input('map-elevation-range', 'value'),
)
def show_elevation_range(value):
    if not value:
        return ''
    return f'Showing resorts from {value[0]:,} ft to {value[1]:,} ft.'


@callback(
    Output('add-resort', 'options'),
    Input('add-resort', 'search_value'),
    Input('data-version', 'data'),
)
def search_operating_resorts(search_value, _version):
    return search_resort_options(search_value, operating_only=True)


@callback(
    Output('wishlist-resort', 'options'),
    Input('wishlist-resort', 'search_value'),
    Input('data-version', 'data'),
)
def search_all_resorts(search_value, _version):
    return search_resort_options(search_value)


@callback(
    Output('add-with', 'options'),
    Input('data-version', 'data'),
)
def refresh_partner_options(_version):
    """Refresh the client-side searchable options after the log changes."""
    return [{'label': name, 'value': name} for name in DATA['with_options']]


@callback(
    Output('refresh-dataset-status', 'children'),
    Output('data-version', 'data', allow_duplicate=True),
    Output('map-elevation-range', 'min'),
    Output('map-elevation-range', 'max'),
    Output('map-elevation-range', 'value'),
    Output('map-elevation-range', 'marks'),
    Input('refresh-dataset-btn', 'n_clicks'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def refresh_resort_dataset(_clicks, version, authenticated):
    unchanged = (no_update,) * 5
    if not authenticated:
        return (dbc.Alert('Unlock Manage Entries before refreshing resort data.', color='danger'), *unchanged)

    try:
        result = refresh_dataset()
        if not result['updated']:
            return (dbc.Alert(result['message'], color='info'), *unchanged)

        refresh_app_data(reuse_resort_catalog=False)
        marks = {ELEVATION_MIN: f'{ELEVATION_MIN:,}', ELEVATION_MAX: f'{ELEVATION_MAX:,}'}
    except Exception as exc:
        app.logger.exception('OpenSkiData refresh failed')
        return (dbc.Alert(f'Refresh failed: {exc}', color='danger'), *unchanged)

    return (
        dbc.Alert(result['message'], color='success'),
        (version or 0) + 1,
        ELEVATION_MIN,
        ELEVATION_MAX,
        [ELEVATION_MIN, ELEVATION_MAX],
        marks,
    )


@callback(
    Output('map-layer-visited', 'hideout'),
    Output('map-layer-wishlist', 'hideout'),
    Output('map-layer-operating', 'hideout'),
    Output('map-layer-abandoned', 'hideout'),
    Output('map-layer-proposed', 'hideout'),
    Input('map-elevation-range', 'value'),
    Input('map-elevation-range', 'min'),
    Input('map-elevation-range', 'max'),
)
def update_map_elevation_filters(value, slider_min, slider_max):
    minimum, maximum = value or [slider_min, slider_max]
    common = {
        'min': minimum,
        'max': maximum,
        'includeMissing': minimum <= slider_min and maximum >= slider_max,
    }
    layer_types = ('visited', 'wishlist', 'operating', 'abandoned', 'proposed')
    return tuple(
        dict(common, layerType=layer_type, color=MAP_LAYER_COLORS[layer_type])
        for layer_type in layer_types
    )


@callback(
    Output('add-entry-password-modal', 'is_open'),
    Output('add-entry-auth', 'data'),
    Output('add-entry-password-error', 'children'),
    Output('add-entry-password', 'value'),
    Input('main_tab_group', 'value'),
    Input('add-entry-unlock', 'n_clicks'),
    State('add-entry-password', 'value'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def gate_add_entry(selected_tab, _clicks, password, authenticated):
    if authenticated:
        return False, True, '', no_update
    if ctx.triggered_id == 'add-entry-unlock':
        if not ADD_ENTRY_PASSWORD:
            return True, False, 'Set ADD_ENTRY_PASSWORD to enable Manage Entries.', ''
        if password == ADD_ENTRY_PASSWORD:
            return False, True, '', ''
        return True, False, 'Incorrect password.', ''
    if selected_tab == 'tab-Manage':
        return True, False, '', no_update
    return False, False, '', no_update


@callback(
    Output('manage-log-grid', 'rowData'),
    Input('data-version', 'data'),
)
def refresh_manage_log(_version):
    log = display_resort_aliases(ss.read_table(RAWLOC)).reset_index(drop=True)
    log.insert(0, 'Entry #', range(1, len(log) + 1))
    log['Date'] = pd.to_datetime(log['Date'])
    log = log.sort_values('Date', ascending=False, kind='stable').reset_index(drop=True)
    log['Date'] = log['Date'].dt.strftime('%Y-%m-%d')
    return log.to_dict('records')


@callback(
    Output('travstats-export-download', 'data'),
    Output('travstats-export-status', 'children'),
    Input('travstats-export-btn', 'n_clicks'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def export_travstats_workbook(_clicks, authenticated):
    if authenticated is not True:
        return no_update, 'Unlock Manage Entries before exporting ski history.'
    try:
        content, places, visits, skipped = export_ski_history(
            ss.read_table(RAWLOC), DATA['gdf1']
        )
    except ValueError as exc:
        return no_update, dbc.Alert(
            html.Pre(str(exc), className='mb-0 text-wrap'), color='danger'
        )
    except Exception:
        app.logger.exception('TravStats workbook export failed')
        return no_update, dbc.Alert('Could not generate the TravStats workbook.', color='danger')
    status = f'Exported {places} places and {visits} visits.'
    if skipped:
        status += f' Excluded {skipped} log entries that record no ski visit.'
    return dcc.send_bytes(
        content, 'travstats-ski-import.xlsx',
        type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    ), status


@callback(
    Output('log-export-download', 'data'),
    Input('log-export-btn', 'n_clicks'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def export_log_archive(_clicks, authenticated):
    if not authenticated:
        return no_update
    log = ss.read_table(RAWLOC)
    for column in ss.RAW_LOG_COLUMNS:
        if column not in log.columns:
            log[column] = pd.NA
    log = log[ss.RAW_LOG_COLUMNS].copy()
    log['Date'] = pd.to_datetime(log['Date'], errors='coerce').dt.strftime('%Y-%m-%d')
    records = []
    for record in log.to_dict(orient='records'):
        clean_record = {}
        for column, value in record.items():
            clean_record[column] = None if pd.isna(value) else str(value) if column != 'Date' else value
        records.append(clean_record)
    archive = {
        'format': 'ski-log-archive',
        'version': 1,
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'columns': ss.RAW_LOG_COLUMNS,
        'records': records,
    }
    return dcc.send_string(
        json.dumps(archive, ensure_ascii=False, indent=2, allow_nan=False),
        filename=f"ski-log-archive-{datetime.now(timezone.utc):%Y%m%d}.json",
        type='application/json',
    )


@callback(
    Output('log-archive-status', 'children'),
    Output('data-version', 'data', allow_duplicate=True),
    Output('log-import-upload', 'contents'),
    Input('log-import-upload', 'contents'),
    State('log-import-upload', 'filename'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def import_log_archive(contents, filename, version, authenticated):
    if not contents:
        return no_update, no_update, no_update
    if not authenticated:
        return dbc.Alert('Unlock Manage Entries before importing a log.', color='danger'), no_update, None
    try:
        if not filename or not filename.lower().endswith('.json'):
            raise ValueError('Choose a .json ski log archive.')
        _header, encoded_data = contents.split(',', 1)
        archive = json.loads(base64.b64decode(encoded_data).decode('utf-8-sig'))
        if archive.get('format') != 'ski-log-archive' or archive.get('version') != 1:
            raise ValueError('This is not a supported ski log archive (expected version 1).')
        archive_columns = archive.get('columns')
        if not isinstance(archive_columns, list) or not set(ss.RAW_LOG_COLUMNS[:-1]).issubset(archive_columns):
            raise ValueError('The archive is missing required ski log columns.')
        records = archive.get('records')
        if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
            raise ValueError('The archive records must be a list of log entries.')

        imported = pd.DataFrame(records)
        for column in ss.RAW_LOG_COLUMNS:
            if column not in imported.columns:
                imported[column] = pd.NA
        imported = imported[ss.RAW_LOG_COLUMNS].copy()
        imported['Date'] = pd.to_datetime(imported['Date'], errors='coerce')
        if imported['Date'].isna().any():
            raise ValueError('Every imported row must have a valid date.')
        imported['Resort'] = imported['Resort'].fillna('').astype(str).str.strip()
        if imported['Resort'].eq('').any():
            raise ValueError('Every imported row must have a resort name.')
        for column in ('Region', 'With', 'Notes'):
            imported[column] = imported[column].fillna('').astype(str)
        imported['Resort ID'] = imported['Resort ID'].replace('', pd.NA)

        existing = ss.read_table(RAWLOC)
        for column in ss.RAW_LOG_COLUMNS:
            if column not in existing.columns:
                existing[column] = pd.NA

        key_columns = ss.RAW_LOG_COLUMNS

        def archive_keys(frame):
            normalized = frame[key_columns].copy()
            normalized['Date'] = pd.to_datetime(normalized['Date'], errors='coerce').dt.strftime('%Y-%m-%d')
            for column in key_columns[1:]:
                normalized[column] = normalized[column].fillna('').astype(str).str.strip()
            return normalized.fillna('').astype(str).agg('\x1f'.join, axis=1)

        incoming_keys = archive_keys(imported)
        deduplicated = imported.loc[~incoming_keys.duplicated()].copy()
        deduplicated_keys = archive_keys(deduplicated)
        existing_keys = set(archive_keys(existing))
        new_rows = deduplicated.loc[~deduplicated_keys.isin(existing_keys)]
        skipped = len(imported) - len(new_rows)
        if new_rows.empty:
            message = f'No new rows imported; skipped {skipped:,} duplicate entries.'
            return dbc.Alert(message, color='info'), no_update, None

        updated = pd.concat([existing, new_rows.reindex(columns=existing.columns)], ignore_index=True)
        ss.write_table(updated, RAWLOC)
        refresh_app_data()
        message = f'Imported {len(new_rows):,} rows; skipped {skipped:,} duplicates.'
        return dbc.Alert(message, color='success'), (version or 0) + 1, None
    except Exception as exc:
        app.logger.exception('Ski log archive import failed')
        return dbc.Alert(f'Import failed: {exc}', color='danger'), no_update, None


@callback(
    Output('manage-wishlist-grid', 'rowData'),
    Input('data-version', 'data'),
)
def refresh_manage_wishlist(_version):
    wishlist = display_resort_aliases(ss.read_table(WISHLOC)).reset_index(drop=True)
    wishlist.insert(0, 'Entry #', range(1, len(wishlist) + 1))
    return wishlist.to_dict('records')


@callback(
    Output('wishlist-region', 'value'),
    Input('wishlist-resort', 'value'),
    prevent_initial_call=True,
)
def autofill_wishlist_region(resort):
    if not resort:
        return ''
    return DATA['resort_by_key'].get(resort, {}).get('Region', '')


@callback(
    Output('wishlist-status', 'children'),
    Output('data-version', 'data', allow_duplicate=True),
    Output('wishlist-resort', 'value'),
    Input('wishlist-add-btn', 'n_clicks'),
    State('wishlist-resort', 'value'),
    State('wishlist-region', 'value'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def add_wishlist_resort(_clicks, resort, region, version, authenticated):
    if not authenticated:
        return dbc.Alert('Unlock Manage Entries before editing the wishlist.', color='danger'), no_update, no_update
    if not resort or not region:
        return dbc.Alert('Select a resort with a region.', color='warning'), no_update, no_update

    resort_info = DATA['resort_by_key'].get(resort)
    if resort_info is None:
        return dbc.Alert('Select a resort from the list.', color='warning'), no_update, no_update
    resort_name = resort_info['Resort']
    resort_id = resort_info['Resort ID']

    existing = ss.read_table(WISHLOC)
    if resort_id and 'Resort ID' in existing.columns and existing['Resort ID'].astype('string').eq(resort_id).any():
        return dbc.Alert(f'{resort_name} is already on the wishlist.', color='warning'), no_update, no_update
    if not resort_id and (
        existing['Resort'].astype(str).str.casefold().eq(str(resort_name).casefold())
        & existing['Region'].astype(str).str.casefold().eq(str(region).casefold())
    ).any():
        return dbc.Alert(f'{resort_name} is already on the wishlist.', color='warning'), no_update, no_update

    try:
        ss.append_wishlist_entry(WISHLOC, resort_name, region, resort_id=resort_id)
        refresh_app_data()
    except Exception as exc:
        return dbc.Alert(f'Wishlist update failed: {exc}', color='danger'), no_update, no_update

    return dbc.Alert(f'Added {resort_name} to the wishlist.', color='success'), (version or 0) + 1, None


@callback(
    Output('remove-entry-confirm', 'displayed'),
    Input('remove-entry-btn', 'n_clicks'),
    State('manage-log-grid', 'selectedRows'),
    prevent_initial_call=True,
)
def confirm_remove_entry(_clicks, selected_rows):
    return bool(selected_rows)


@callback(
    Output('wishlist-remove-confirm', 'displayed'),
    Input('wishlist-remove-btn', 'n_clicks'),
    State('manage-wishlist-grid', 'selectedRows'),
    prevent_initial_call=True,
)
def confirm_remove_wishlist(_clicks, selected_rows):
    return bool(selected_rows)


@callback(
    Output('wishlist-status', 'children', allow_duplicate=True),
    Output('data-version', 'data', allow_duplicate=True),
    Output('manage-wishlist-grid', 'selectedRows'),
    Input('wishlist-remove-confirm', 'submit_n_clicks'),
    State('manage-wishlist-grid', 'selectedRows'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def remove_wishlist_resort(_confirmed, selected_rows, version, authenticated):
    if not authenticated:
        return dbc.Alert('Unlock Manage Entries before editing the wishlist.', color='danger'), no_update, []
    if not selected_rows:
        return dbc.Alert('Select a wishlist resort first.', color='warning'), no_update, []

    entry_number = selected_rows[0].get('Entry #')
    try:
        ss.delete_table_entry(WISHLOC, entry_number)
        refresh_app_data()
    except Exception as exc:
        return dbc.Alert(f'Wishlist update failed: {exc}', color='danger'), no_update, no_update

    resort = selected_rows[0].get('Resort', 'Resort')
    return dbc.Alert(f'Removed {resort} from the wishlist.', color='success'), (version or 0) + 1, []


@callback(
    Output('remove-status', 'children'),
    Output('data-version', 'data', allow_duplicate=True),
    Output('id_Dropdown', 'options', allow_duplicate=True),
    Output('manage-log-grid', 'selectedRows'),
    Input('remove-entry-confirm', 'submit_n_clicks'),
    State('manage-log-grid', 'selectedRows'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def remove_log_entry(_confirmed, selected_rows, version, authenticated):
    if not authenticated:
        return dbc.Alert('Unlock Manage Entries before removing rows.', color='danger'), no_update, no_update, []
    if not selected_rows:
        return dbc.Alert('Select a log entry first.', color='warning'), no_update, no_update, []

    entry_number = selected_rows[0].get('Entry #')
    try:
        ss.delete_log_entry(RAWLOC, entry_number)
        refresh_app_data()
    except Exception as exc:
        return dbc.Alert(f'Remove failed: {exc}', color='danger'), no_update, no_update, no_update

    return (
        dbc.Alert(f'Removed entry #{entry_number}.', color='success', className='d-inline-block mb-0'),
        (version or 0) + 1,
        DATA['with_options'],
        [],
    )


@callback(
    Output('add-status', 'children'),
    Output('data-version', 'data'),
    Output('id_Dropdown', 'options'),
    Output('add-date', 'date'),
    Output('add-resort', 'value'),
    Output('add-with', 'value'),
    Output('add-with-other', 'value'),
    Output('add-notes', 'value'),
    Input('add-save-btn', 'n_clicks'),
    State('add-date', 'date'),
    State('add-resort', 'value'),
    State('add-with', 'value'),
    State('add-with-other', 'value'),
    State('add-notes', 'value'),
    State('data-version', 'data'),
    State('add-entry-auth', 'data'),
    prevent_initial_call=True,
)
def save_log_entry(n_clicks, date, resort, with_who, other_names, notes, version, authenticated):
    blank = (no_update,) * 8
    if not n_clicks:
        return blank
    if not authenticated:
        return (dbc.Alert('Unlock Add Entry before saving.', color='danger'), *blank[1:])

    resort_info = DATA['resort_by_key'].get(resort)
    if resort_info is None:
        return (dbc.Alert('Select a resort from the list.', color='warning'), *blank[1:])
    resort_name = resort_info['Resort']
    resort_id = resort_info['Resort ID']
    region = resort_info.get('Region') or ''

    missing = []
    if not date:
        missing.append('Date')
    if not resort:
        missing.append('Resort')
    selected_names = with_who if isinstance(with_who, (list, tuple)) else [with_who]
    typed_names = str(other_names or '').split(',')
    all_names = [str(name).strip() for name in [*selected_names, *typed_names] if str(name or '').strip()]
    with_who = ', '.join(dict.fromkeys(all_names))
    if not with_who:
        missing.append('With')
    if missing:
        return (
            dbc.Alert(f'Missing: {", ".join(missing)}', color='warning', className='d-inline-block mb-0'),
            *blank[1:],
        )

    try:
        ss.append_log_entry(
            RAWLOC, date, resort_name, region, with_who, notes or '', resort_id=resort_id
        )
        refresh_app_data()
    except Exception as exc:
        return (
            dbc.Alert(f'Save failed: {exc}', color='danger', className='d-inline-block mb-0'),
            *blank[1:],
        )

    return (
        dbc.Alert(f'Saved {resort_name} on {date}', color='success', className='d-inline-block mb-0'),
        (version or 0) + 1,
        DATA['with_options'],
        None,
        None,
        [],
        '',
        '',
    )


@callback(
    Output('tabs-content-output', 'children'),
    Output('manage-entries-panel', 'style'),
    Output('filter-row', 'style'),
    Input('main_tab_group', 'value'),
    Input('id_Dropdown', 'value'),
    Input('id_Radio', 'value'),
    Input('data-version', 'data'),
    Input('add-entry-auth', 'data'),
    Input('map-elevation-range', 'value'),
)
def update_tabs(sel_tab, with_name, metric, _version, authenticated, elevation_range):
    show_add = {'display': 'block'} if sel_tab == 'tab-Manage' and authenticated else {'display': 'none'}
    show_filters = {'display': 'none'} if sel_tab == 'tab-Manage' else {'display': 'flex'}

    if sel_tab == 'tab-Manage':
        message = html.Div() if authenticated else html.Div('Unlock Manage Entries to continue.')
        return message, show_add, show_filters

    # These controls do not affect table or graph data. Avoid regenerating
    # those views when the map slider or Manage Entries authentication changes.
    if ctx.triggered_id == 'add-entry-auth':
        return no_update, show_add, show_filters
    if sel_tab in ('tab-Table', 'tab-Graph') and ctx.triggered_id == 'map-elevation-range':
        return no_update, show_add, show_filters

    # Changing the table/graph metric does not change map contents; keep the
    # current iframe instead of rebuilding its GeoJSON and tile configuration.
    if sel_tab == 'tab-Map' and ctx.triggered_id in ('id_Radio', 'map-elevation-range'):
        return no_update, show_add, show_filters

    # Detail Log and Agg Summary use the raw log so unmatched resorts remain
    # included. Add geographic codes/elevations where the resort map can match.
    if metric == 'Wishlist':
        source = (
            wishlist_graph_data()
            if sel_tab == 'tab-Graph' else display_resort_aliases(DATA['dfw'])
        )
    elif sel_tab == 'tab-Table' and metric in ('Detail_Log', 'Agg_Summary'):
        source = DATA['df1']
        if metric == 'Agg_Summary':
            resort_meta = DATA['gdf1'][
                ['Resort', 'code_hasc', 'Total elevation (ft)']
            ].drop_duplicates('Resort')
            source = source.merge(resort_meta, on='Resort', how='left')
            if 'Region' in source.columns:
                source['code_hasc'] = source['code_hasc'].fillna(source['Region'])
    else:
        source = DATA['S1']
    filtered = source if metric == 'Wishlist' else ss.search_with(source, with_name)

    if sel_tab == 'tab-Table':
        dff = ss.ski_stats(filtered, metric)
        display_df = dff.drop(columns=['id'], errors='ignore')
        if metric == 'Agg_Summary':
            dff['Value'] = dff['Value'].fillna('No data').astype(str)
            content = html.Div([
                html.H4(f'Table: {METRIC_LABELS[metric]}'),
                dbc.Table.from_dataframe(dff, striped=True, bordered=True, hover=True),
            ])
            return content, show_add, show_filters
        content = html.Div([
            html.H4(f'Table: {METRIC_LABELS[metric]}'),
            dag.AgGrid(
                rowData=display_df.to_dict('records'),
                columnDefs=[{'field': c} for c in display_df.columns if c != 'index'],
                dashGridOptions={'pagination': True, 'paginationPageSize': 50},
                style={'height': '600px', 'width': '100%'},
            ),
        ])
        return content, show_add, show_filters

    if sel_tab == 'tab-Graph':
        fig = ss.ski_histogram(filtered, metric)
        content = html.Div([
            html.H4(f'Graph: {METRIC_LABELS[metric]}'),
            dcc.Graph(id='my-graph', figure=fig),
        ])
        return content, show_add, show_filters

    if sel_tab == 'tab-Map':
        map_log = ss.search_with(DATA['S1'], with_name)
        resort_stats = ss.ski_stats(map_log, 'Agg_by_Resort')
        map_stats = resort_stats.drop(columns=['Resort'], errors='ignore')
        if 'id' in DATA['gdf1'].columns and 'id' in map_stats.columns:
            map_points = DATA['gdf1'].merge(map_stats, on='id', how='inner')
        else:
            map_points = DATA['gdf1'].merge(resort_stats, on='Resort', how='inner')
        map_fields = [
            'id', 'Resort', 'ResortKey', 'status', 'Total elevation (ft)',
            'count', 'first', 'last', 'With', 'geometry',
        ]
        map_points = map_points[
            [field for field in map_fields if field in map_points.columns]
        ]
        # GeoJSON properties need JSON-compatible dates for the resort tooltips.
        for field in ('first', 'last'):
            map_points[field] = map_points[field].dt.strftime('%Y-%m-%d')
        visited_data = json.loads(map_points.to_json())
        # Let Leaflet own wishlist visibility. Its checkbox can reuse these
        # small, already loaded data without a callback swapping in an empty URL.
        wishlist_data = json.loads(DATA['W1'][MAP_OVERLAY_FIELDS].to_json())
        initial_range = elevation_range or [ELEVATION_MIN, ELEVATION_MAX]

        def geojson_layer(layer_id, layer_type, *, data=None, url=None):
            props = {
                'id': layer_id,
                'pointToLayer': {'variable': 'skiMapFunctions.pointToLayer'},
                'onEachFeature': {'variable': 'skiMapFunctions.onEachFeature'},
                'filter': {'variable': 'skiMapFunctions.filterByElevation'},
                'hideout': {
                    'layerType': layer_type,
                    'color': MAP_LAYER_COLORS[layer_type],
                    'min': initial_range[0],
                    'max': initial_range[1],
                    'includeMissing': (
                        initial_range[0] <= ELEVATION_MIN and initial_range[1] >= ELEVATION_MAX
                    ),
                },
            }
            if data is not None:
                props['data'] = data
            else:
                props['url'] = url or '/map-layer/empty'
            return dl.GeoJSON(**props)

        bounds = [[39, -98], [39, -98]]
        if not map_points.empty:
            min_x, min_y, max_x, max_y = map_points.total_bounds
            pad_x = max((max_x - min_x) * 0.05, 0.5)
            pad_y = max((max_y - min_y) * 0.05, 0.5)
            bounds = [
                [float(min_y - pad_y), float(min_x - pad_x)],
                [float(max_y + pad_y), float(max_x + pad_x)],
            ]
        map_component = dl.MapContainer(
            [
                dl.LayersControl(
                    [
                        dl.BaseLayer(
                            dl.TileLayer(
                                url='https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
                                attribution='&copy; OpenStreetMap contributors',
                            ),
                            name='OpenStreetMap', checked=True,
                        ),
                        dl.BaseLayer(
                            dl.TileLayer(
                                url='https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
                                attribution='Sources: Esri, DigitalGlobe, GeoEye, i-cubed, USDA FSA, USGS, and the GIS User Community',
                            ),
                            name='Satellite', checked=False,
                        ),
                        dl.BaseLayer(
                            dl.TileLayer(
                                url='https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png',
                                attribution='Map data: &copy; OpenStreetMap contributors, SRTM | Map style: &copy; OpenTopoMap',
                            ),
                            name='Topographic Map', checked=False,
                        ),
                        dl.Overlay(
                            geojson_layer(
                                'map-layer-visited', 'visited', data=visited_data,
                            ),
                            name='Resorts Data', checked=True,
                        ),
                        dl.Overlay(
                            geojson_layer(
                                'map-layer-wishlist', 'wishlist', data=wishlist_data,
                            ),
                            name='Wishlist', checked=True,
                        ),
                        dl.Overlay(
                            geojson_layer('map-layer-operating', 'operating'),
                            name='Operating Resorts', checked=False,
                        ),
                        dl.Overlay(
                            geojson_layer('map-layer-abandoned', 'abandoned'),
                            name='Abandoned / Closed Resorts', checked=False,
                        ),
                        dl.Overlay(
                            geojson_layer('map-layer-proposed', 'proposed'),
                            name='Proposed Resorts', checked=False,
                        ),
                    ],
                    id='map-layers-control',
                    collapsed=True,
                    sortLayers=False,
                    overlays=['Resorts Data', 'Wishlist'],
                ),
            ],
            id='map',
            center=[39, -98],
            zoom=4,
            bounds=bounds,
            boundsOptions={'padding': [20, 20], 'maxZoom': 5},
            style={'width': '100%', 'height': '600px'},
            scrollWheelZoom=True,
        )
        content = html.Div([
            html.H4('Map'),
            map_component,
        ])
        return content, show_add, show_filters

    return html.Div('Unknown tab'), show_add, show_filters


if __name__ == '__main__':
    debug_mode = os.environ.get('DASH_DEBUG', '').strip().lower() in {
        '1', 'true', 'yes', 'on',
    }
    app.run(debug=debug_mode, host='0.0.0.0', port=8050)
