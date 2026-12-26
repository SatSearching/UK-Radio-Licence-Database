"""SQLite data access for the Wireless Telegraphy Register browser."""

import csv
import datetime
import html
import json
import math
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid

import folium
from bng_latlon import OSGB36toWGS84
from folium.plugins import MarkerCluster


class OperationCancelled(Exception):
    """Raised when a caller cancels an operation."""


def _check_cancelled(cancelled):
    if cancelled and cancelled():
        raise OperationCancelled("Operation cancelled")


def _progress(progress, current, total):
    if progress:
        progress(current, total)


def initialize_database(db_path):
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS licences (
                id INTEGER PRIMARY KEY,
                frequency_mhz REAL,
                licensee TEXT, licence_number TEXT, site TEXT, ngr TEXT,
                emission TEXT, sector TEXT, latitude REAL, longitude REAL,
                raw_json TEXT NOT NULL, issue_date TEXT
            );
            CREATE INDEX IF NOT EXISTS licences_frequency ON licences(frequency_mhz);
            CREATE INDEX IF NOT EXISTS licences_sector ON licences(sector);
            CREATE INDEX IF NOT EXISTS licences_licensee ON licences(licensee);
            CREATE INDEX IF NOT EXISTS licences_latitude ON licences(latitude);
            CREATE INDEX IF NOT EXISTS licences_longitude ON licences(longitude);
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS postcode_cache (
                postcode TEXT PRIMARY KEY, latitude REAL NOT NULL, longitude REAL NOT NULL
            );
        """)
        migrate_database(db)


def migrate_database(db):
    """Add and backfill the issue_date column on databases created by older versions."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(licences)")}
    if not columns:
        return
    if "issue_date" not in columns:
        db.execute("ALTER TABLE licences ADD COLUMN issue_date TEXT")
    done = db.execute("SELECT 1 FROM metadata WHERE key='issue_date_backfilled'").fetchone()
    if not done:
        updates = []
        for row_id, raw_json in db.execute("SELECT id, raw_json FROM licences WHERE issue_date IS NULL"):
            date = raw_issue_date(raw_json)
            if date:
                updates.append((date, row_id))
        db.executemany("UPDATE licences SET issue_date=? WHERE id=?", updates)
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('issue_date_backfilled', '1')")
    db.execute("CREATE INDEX IF NOT EXISTS licences_issue_date ON licences(issue_date)")


def _normalise_header(value):
    return re.sub(r"[^a-z0-9]+", "", value.lower())


_ALIASES = {
    "frequency_mhz": ("frequency", "frequencymhz", "frequencykhz", "frequencyhz",
                      "frequencyghz", "freq", "freqmhz", "freqkhz",
                      "assignedfrequency", "assignedfrequencymhz", "channel frequency",
                      "transmitfrequency", "transmitterfrequency", "txfrequency",
                      "rxfrequency", "receivefrequency", "radiofrequency"),
    "licensee": ("licensee", "licencee", "licenseename", "licenceename",
                 "licenseeorganisation", "licenceeorganisation", "organisation", "organization",
                 "licenceecompany", "licenseecompany", "ap_name"),
    "licence_number": ("licencenumber", "licensenumber", "licenceno", "licenseno",
                       "licencereference", "licensereference", "licenceid", "licenseid",
                       "lic no", "li_name"),
    "site": ("site", "sitename", "station", "stationname", "location", "locationname", "eac_location"),
    "ngr": ("ngr", "gridreference", "nationalgridreference", "osgridreference", "gridref", "bng_letter"),
    "emission": ("emission", "emissioncode", "emissionclass", "classofemission",
                 "emissiondesignator", "emissiondesignation", "emissions", "eqe_emi",
                 "modulation", "emission / bandwidth", "bandwidth", "channel_width"),
    "sector": ("sector", "businesssector", "licencesector", "licensesector",
               "licence product", "license product", "product"),
    "latitude": ("latitude", "lat", "wgs84latitude", "latitude_wgs84", "latitiude"),
    "longitude": ("longitude", "lon", "lng", "long", "wgs84longitude", "longitude_wgs84"),
    "easting": ("easting", "eastings", "bng easting"),
    "northing": ("northing", "northings", "bng northing"),
}
_ALIASES = {key: tuple(_normalise_header(s) for s in values) for key, values in _ALIASES.items()}


def _columns(headers):
    normal = {_normalise_header(h): h for h in headers if h}
    result = {}
    for key, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in normal:
                result[key] = normal[alias]
                break
    return result


_DATE_KEYS = tuple(_normalise_header(k) for k in (
    "licence issue date", "license issue date", "issue date", "date issued", "issued",
    "licence issued", "licence date", "grant date", "date granted", "start date",
    "modified date", "date modified", "last modified", "last modified date", "modified",
    "variation date", "date varied", "last varied", "change date", "date changed",
    "last updated", "updated date", "date updated", "amended date"))


def normalise_date(value):
    """Return a YYYY-MM-DD string for common WTR date formats, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    text = re.split(r"[T\s]", text, maxsplit=1)[0]
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if match:
        year, month, day = map(int, match.groups())
    else:
        match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
        if not match:
            return None
        day, month, year = map(int, match.groups())
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None


def raw_issue_date(raw_json):
    """Latest issue/change date found in a raw row (dict or JSON), as YYYY-MM-DD."""
    if not raw_json:
        return None
    try:
        raw = json.loads(raw_json) if isinstance(raw_json, (str, bytes)) else raw_json
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    dates = [normalise_date(v) for k, v in raw.items() if _normalise_header(str(k)) in _DATE_KEYS]
    dates = [d for d in dates if d]
    return max(dates) if dates else None


def _frequency(value, header=""):
    value = str(value or "").strip().replace(",", "")
    if not value:
        return None
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z]*)", value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    if not unit:
        h = _normalise_header(header)
        unit = next((u for u in ("ghz", "mhz", "khz", "hz") if h.endswith(u)), "")
        if not unit and number >= 1000000:
            unit = "hz"
    multiplier = {"ghz": 1000, "mhz": 1, "khz": .001, "hz": .000001, "": 1}.get(unit)
    if multiplier is None or not math.isfinite(number) or number < 0:
        return None
    return number * multiplier


def _number(value):
    try:
        result = float(str(value).strip().replace(",", ""))
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def bng_to_wgs84(easting, northing):
    """Convert British National Grid metres to WGS84."""
    e, n = float(easting), float(northing)
    if not (math.isfinite(e) and math.isfinite(n) and 0 <= e <= 700000 and 0 <= n <= 1300000):
        raise ValueError("Invalid British National Grid coordinates")
    return tuple(OSGB36toWGS84(e, n))


def ngr_to_wgs84(text):
    """Convert a standard lettered National Grid reference to WGS84."""
    ref = re.sub(r"\s+", "", str(text).upper())
    match = re.fullmatch(r"([A-HJ-Z]{2})(\d{0,10})", ref)
    if not match or len(match.group(2)) % 2:
        raise ValueError("Invalid National Grid reference")
    letters, digits = match.groups()
    def index(letter):
        i = ord(letter)-ord("A")
        return i-1 if i > 8 else i
    l1, l2 = map(index, letters)
    e = ((l1-2) % 5)*500000 + (l2 % 5)*100000
    n = (19-l1//5*5-l2//5)*100000
    if not (0 <= e < 700000 and 0 <= n < 1300000):
        raise ValueError("National Grid reference outside Great Britain")
    if digits:
        half = len(digits)//2
        factor = 10**(5-half)
        e += int(digits[:half])*factor
        n += int(digits[half:])*factor
    return bng_to_wgs84(e, n)


def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dlat, dlon = lat2-lat1, lon2-lon1
    h = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 3958.7613 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def _coordinates(row, cols):
    lat, lon = _number(row.get(cols.get("latitude", ""))), _number(row.get(cols.get("longitude", "")))
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        return lat, lon
    east, north = _number(row.get(cols.get("easting", ""))), _number(row.get(cols.get("northing", "")))
    try:
        if east is not None and north is not None:
            return bng_to_wgs84(east, north)
        ngr = row.get(cols.get("ngr", ""), "")
        if ngr:
            return ngr_to_wgs84(ngr)
    except (ValueError, TypeError):
        pass
    return None, None


def import_csv(csv_path, db_path, progress=None, cancelled=None):
    """Atomically replace the current dataset with a CSV file."""
    _check_cancelled(cancelled)
    initialize_database(db_path)
    # Count records without loading a potentially large register into memory.
    def open_csv():
        return open(csv_path, "r", encoding=encoding, newline="")
    encoding = "utf-8-sig"
    try:
        with open_csv() as f:
            while f.read(65536):
                _check_cancelled(cancelled)
    except UnicodeDecodeError:
        encoding = "cp1252"
    with open_csv() as f:
        sample = f.read(8192)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        f.seek(0)
        total = 0
        rows = csv.reader(f, dialect)
        next(rows, None)
        for _ in rows:
            _check_cancelled(cancelled)
            total += 1
            if total % 1000 == 0:
                _progress(progress, total, 0)
        _progress(progress, total, 0)
    _check_cancelled(cancelled)
    with open_csv() as f, sqlite3.connect(db_path) as db:
        reader = csv.DictReader(f, dialect=dialect)
        if not reader.fieldnames or not _columns(reader.fieldnames).get("frequency_mhz"):
            raise ValueError("CSV must include a frequency column")
        cols = _columns(reader.fieldnames)
        db.execute("DELETE FROM licences")
        count = 0
        for row in reader:
            _check_cancelled(cancelled)
            lat, lon = _coordinates(row, cols)
            def value(key):
                return (row.get(cols.get(key, "")) or "").strip()
            db.execute("""INSERT INTO licences
                (frequency_mhz, licensee, licence_number, site, ngr, emission, sector,
                 latitude, longitude, raw_json, issue_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (_frequency(value("frequency_mhz"), cols["frequency_mhz"]),
                 value("licensee"), value("licence_number"), value("site"), value("ngr"),
                 value("emission"), value("sector"), lat, lon, json.dumps(row, ensure_ascii=False),
                 raw_issue_date(row)))
            count += 1
            if count % 1000 == 0 or count == total:
                _progress(progress, count, total)
        _check_cancelled(cancelled)
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('issue_date_backfilled', '1')")
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_updated', ?)",
                   (datetime.datetime.now(datetime.timezone.utc).isoformat(),))
    return count


MODES = ("Analogue (FM/NFM)", "Analogue (AM)", "DMR", "NXDN / dPMR", "TETRA", "P25", "Digital (Other)")
_EXACT_MODES = {
    **dict.fromkeys(("7K60FXE", "7K60FXW", "7K60F7E", "7K60F7W"), "DMR"),
    **dict.fromkeys(("4K00F1E", "4K00F1W", "8K30F1E", "8K30F1W"), "NXDN / dPMR"),
    **dict.fromkeys(("25K0D7W", "25K0G7W"), "TETRA"),
    **dict.fromkeys(("8K10F1E", "11K2F1E"), "P25"),
}


_EMISSION_KEYS = tuple(_normalise_header(k) for k in (
    "emission", "emission code", "emission_code", "emission class", "class of emission",
    "class_of_emission", "modulation", "emission designator", "emission_designator",
    "emission designation", "emissions", "eqe_emi"))


def raw_emission(raw_json):
    """Find an emission value in a stored raw JSON row, whatever the header was called."""
    if not raw_json:
        return None
    try:
        raw = json.loads(raw_json) if isinstance(raw_json, (str, bytes)) else raw_json
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    normal = {_normalise_header(str(k)): v for k, v in raw.items()}
    for key in _EMISSION_KEYS:
        value = normal.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def decode_mode(emission, raw_json=None):
    """Translate an ITU emission designator into a plain scanner mode label."""
    if emission is None or not str(emission).strip():
        emission = raw_emission(raw_json)
    if emission is None:
        return None
    code = str(emission).strip().upper()
    if not code:
        return None
    if len(code) > 7:
        code = code[:7]
    if code in _EXACT_MODES:
        return _EXACT_MODES[code]
    if code.endswith(("F3E", "G3E", "F3D")):
        return "Analogue (FM/NFM)"
    if code.endswith("A3E"):
        return "Analogue (AM)"
    if code.endswith(("G7E", "G7W")):
        return "DMR"
    if code.endswith(("F1E", "F1D", "F7W", "D7W")):
        return "Digital (Other)"
    return str(emission).strip()


def _search(filters):
    filters = filters or {}
    where, params = [], []
    for key, op in (("min_frequency", ">="), ("max_frequency", "<=")):
        if filters.get(key) not in (None, ""):
            value = _number(filters[key])
            if value is None:
                raise ValueError(f"Invalid {key}")
            where.append(f"frequency_mhz {op} ?")
            params.append(value)
    if filters.get("frequency") not in (None, ""):
        frequency = _number(filters["frequency"])
        tolerance = _number(filters.get("tolerance", 0) or 0)
        if frequency is None or tolerance is None or tolerance < 0:
            raise ValueError("Invalid frequency or tolerance")
        where.append("frequency_mhz BETWEEN ? AND ?")
        params.extend((frequency-tolerance, frequency+tolerance))
    for key in ("licensee", "licence_number", "emission"):
        if filters.get(key) not in (None, ""):
            term = str(filters[key]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append(f"{key} LIKE ? ESCAPE '\\'")
            params.append(f"%{term}%")
    if filters.get("mode") not in (None, ""):
        where.append("decode_mode(emission, raw_json) = ?")
        params.append(str(filters["mode"]))
    if filters.get("sector") not in (None, ""):
        where.append("sector = ? COLLATE NOCASE")
        params.append(str(filters["sector"]))
    if filters.get("issued_since") not in (None, ""):
        since = normalise_date(filters["issued_since"])
        if since is None:
            raise ValueError("Invalid date; use YYYY-MM-DD")
        where.append("issue_date >= ?")
        params.append(since)
    lat, lon = filters.get("latitude"), filters.get("longitude")
    has_location = lat not in (None, "") and lon not in (None, "")
    if (lat not in (None, "")) != (lon not in (None, "")):
        raise ValueError("Both latitude and longitude are required")
    if has_location:
        lat, lon = _number(lat), _number(lon)
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid location")
    radius = filters.get("radius_miles")
    if radius not in (None, ""):
        radius = _number(radius)
        if radius is None or radius < 0 or not has_location:
            raise ValueError("Invalid radius or missing location")
        angle = min(math.pi, radius / 3958.7613)
        delta_lat = math.degrees(angle)
        bounds = ["latitude BETWEEN ? AND ?"]
        bound_params = [max(-90, lat-delta_lat), min(90, lat+delta_lat)]
        if abs(lat) + delta_lat < 90:
            delta_lon = math.degrees(math.asin(min(1, math.sin(angle) / math.cos(math.radians(lat)))))
            low, high = lon-delta_lon, lon+delta_lon
            if low < -180:
                bounds.append("(longitude >= ? OR longitude <= ?)")
                bound_params.extend((low+360, high))
            elif high > 180:
                bounds.append("(longitude >= ? OR longitude <= ?)")
                bound_params.extend((low, high-360))
            else:
                bounds.append("longitude BETWEEN ? AND ?")
                bound_params.extend((low, high))
        within = "(" + " AND ".join(bounds) + " AND distance_miles <= ?)"
        if filters.get("include_unmapped"):
            within = f"({within} OR latitude IS NULL OR longitude IS NULL)"
        where.append(within)
        params.extend(bound_params)
        params.append(radius)
    return where, params, (lat, lon) if has_location else None


_SORTS = {"id", "frequency_mhz", "licensee", "licence_number", "site", "ngr",
          "emission", "mode", "sector", "latitude", "longitude", "distance_miles", "issue_date"}


def _query(db, filters, sort, descending):
    if sort not in _SORTS:
        raise ValueError("Invalid sort column")
    where, params, location = _search(filters)
    if location:
        distance = "distance_miles(latitude, longitude, ?, ?)"
        select_params = list(location)
    else:
        distance, select_params = "NULL", []
    base = f"SELECT licences.*, decode_mode(emission, raw_json) AS mode, {distance} AS distance_miles FROM licences"
    # A subquery makes the computed distance usable in WHERE and ORDER BY.
    sql = f"SELECT * FROM ({base})"
    if where:
        sql += " WHERE " + " AND ".join(where)
    params = select_params + params
    if filters and filters.get("dedupe"):
        sql = (f"SELECT * FROM ({sql}) WHERE id IN "
               f"(SELECT MIN(id) FROM ({sql}) GROUP BY frequency_mhz, licensee)")
        params = params + params
    direction = "DESC" if descending else "ASC"
    return sql, params, f" ORDER BY {sort} {direction}, id ASC"


def _connect(db_path):
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    try:
        migrate_database(db)
        db.commit()
    except sqlite3.Error:
        pass
    db.create_function("decode_mode", 2, decode_mode, deterministic=True)
    db.create_function("distance_miles", 4, lambda lat, lon, a, b:
                       None if lat is None or lon is None else haversine_miles(lat, lon, a, b),
                       deterministic=True)
    return db


def query_licences(db_path, filters, limit=100, offset=0, sort="frequency_mhz", descending=False):
    if not isinstance(limit, int) or not isinstance(offset, int) or limit < 0 or offset < 0:
        raise ValueError("limit and offset must be non-negative integers")
    with _connect(db_path) as db:
        sql, params, order = _query(db, filters, sort, descending)
        total = db.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
        rows = db.execute(sql + order + " LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
    return [dict(row) for row in rows], total


def list_sectors(db_path):
    with sqlite3.connect(db_path) as db:
        return [r[0] for r in db.execute(
            "SELECT DISTINCT sector FROM licences WHERE sector IS NOT NULL AND TRIM(sector) != '' ORDER BY sector COLLATE NOCASE")]


def database_status(db_path):
    with sqlite3.connect(db_path) as db:
        count = db.execute("SELECT COUNT(*) FROM licences").fetchone()[0]
        updated = db.execute("SELECT value FROM metadata WHERE key='last_updated'").fetchone()
        return count, updated[0] if updated else None


def resolve_location(db_path, text, cancelled=None):
    _check_cancelled(cancelled)
    text = str(text or "").strip()
    if not text:
        raise ValueError("Enter a postcode or National Grid reference")
    compact = re.sub(r"\s+", "", text).upper()
    if re.fullmatch(r"[A-HJ-Z]{2}\d{0,10}", compact) and len(compact[2:]) % 2 == 0:
        return ngr_to_wgs84(compact)
    initialize_database(db_path)
    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT latitude, longitude FROM postcode_cache WHERE postcode=?", (compact,)).fetchone()
    if row:
        return tuple(row)
    url = "https://api.postcodes.io/postcodes/" + urllib.parse.quote(compact, safe="")
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            payload = json.load(response)
        result = payload["result"]
        lat, lon = float(result["latitude"]), float(result["longitude"])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid coordinates returned by postcode service")
    except (urllib.error.URLError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Postcode lookup failed") from exc
    _check_cancelled(cancelled)
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT OR REPLACE INTO postcode_cache VALUES (?, ?, ?)", (compact, lat, lon))
    return lat, lon


def _output(db_path, filters, output_path, progress, cancelled, kind):
    _check_cancelled(cancelled)
    path = os.fspath(output_path)
    temporary = path + "." + uuid.uuid4().hex + ".partial"
    count = 0
    try:
        with _connect(db_path) as db:
            sql, params, order = _query(db, filters, "frequency_mhz", False)
            total = db.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
            cursor = db.execute(sql + order, params)
            with open(temporary, "w", encoding="utf-8", newline="") as out:
                if kind == "csv":
                    columns = ["Location", "Name", "Frequency", "Duplex", "Offset", "Tone",
                               "rToneFreq", "cToneFreq", "DtcsCode", "DtcsPolarity", "Mode", "TStep", "Skip", "Comment"]
                    writer = csv.DictWriter(out, fieldnames=columns)
                    writer.writeheader()
                else:
                    map_ = folium.Map(location=[54.5, -3], zoom_start=6, tiles="CartoDB positron")
                    folium.TileLayer("CartoDB dark_matter", name="Dark Map").add_to(map_)
                    folium.TileLayer("Esri.WorldImagery", name="Satellite").add_to(map_)
                    cluster = MarkerCluster().add_to(map_)
                    bounds = []
                processed = 0
                for row in cursor:
                    _check_cancelled(cancelled)
                    row = dict(row)
                    if kind == "csv" and row["frequency_mhz"] is not None:
                        name = row["licensee"] or row["site"] or ""
                        if name.lstrip().startswith(("=", "+", "-", "@")) or name.startswith(("\t", "\r", "\n")):
                            name = "'" + name
                        writer.writerow({"Location": count, "Name": name,
                                         "Frequency": f'{row["frequency_mhz"]:.6f}',
                                         "Duplex": "off", "Offset": "0", "rToneFreq": "88.5",
                                         "cToneFreq": "88.5", "DtcsCode": "23",
                                         "DtcsPolarity": "NN", "Mode": "FM", "TStep": "12.5",
                                         "Comment": _csv_text("Mode: " + row["mode"]) if row.get("mode") else ""})
                        count += 1
                    elif row["latitude"] is not None and row["longitude"] is not None:
                        if kind == "map":
                            parts = (row["licensee"], row["site"],
                                     f'{row["frequency_mhz"]} MHz' if row["frequency_mhz"] is not None else "")
                            popup = "<br>".join(
                                html.escape(str(part)).replace("`", "&#96;").replace("$", "&#36;")
                                for part in parts if part
                            )
                            point = [row["latitude"], row["longitude"]]
                            folium.Marker(point, popup=folium.Popup(popup)).add_to(cluster)
                            bounds.append(point)
                            count += 1
                    processed += 1
                    if processed % 1000 == 0 or processed == total:
                        _progress(progress, processed, total)
                if kind == "map":
                    if bounds:
                        map_.fit_bounds(bounds, max_zoom=14)
                    folium.LayerControl().add_to(map_)
                    out.write(map_.get_root().render())
            _check_cancelled(cancelled)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return count


def _csv_text(text):
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def export_scanner_csv(db_path, filters, output_path, progress=None, cancelled=None):
    """Export CHIRP memories with receive-only and compatibility defaults, not inferred modes."""
    return _output(db_path, filters, output_path, progress, cancelled, "csv")


def generate_map(db_path, filters, output_path, progress=None, cancelled=None):
    return _output(db_path, filters, output_path, progress, cancelled, "map")
