# Ski Log

A Dash app for recording ski days, keeping a resort wishlist, and viewing ski statistics and maps.

## Run locally

From the project directory, install the requirements and start the app.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open [Ski Log](http://localhost:8050). Startup creates missing Parquet files under `Data/`, including empty detail and wishlist tables. It preserves existing files. Run `python initialize_data.py` to initialize the files without starting Dash.

Set `ADD_ENTRY_PASSWORD` in your environment before starting the app to unlock **Manage Entries**. Then use **Check for and download latest resort data** to populate the map and resort picker. The refresh downloads resort data from [OpenSkiData](https://openskidata.org/) and public-domain administrative boundaries from [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/). The app can start offline with empty data.

Keep `Data/` outside Git. It contains the local ski log and wishlist, including any companion names and notes you enter.

## Run with Docker

The [Dockerfile](Dockerfile) installs the Python packages from [requirements.txt](requirements.txt). The [Compose example](compose.yaml) keeps your log, wishlist, and downloaded GIS files in the `ski_data` volume. With Docker and its Compose plugin installed, run this from the project directory.

```sh
docker compose up -d --build
docker compose logs -f skilog
```

Open [Ski Log](http://localhost:8050). To enable **Manage Entries**, set `ADD_ENTRY_PASSWORD` in your shell or in a local `.env` file before running `docker compose up`. Then select **Check for and download latest resort data** to load the resort catalog.

To use Docker directly, run these commands instead.

```sh
docker build -t dash-ski-log .
docker run -d --name dash-ski-log -p 127.0.0.1:8050:8050 \
  -e ADD_ENTRY_PASSWORD -v dash_ski_data:/app/Data dash-ski-log
```

Stop the Compose app with `docker compose down`. Your data stays in the named volume. The standalone example uses a separate volume called `dash_ski_data`.
