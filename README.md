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
