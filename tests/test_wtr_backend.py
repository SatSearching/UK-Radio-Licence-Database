import csv
import json
import sqlite3
from pathlib import Path

import pytest

import wtr_backend as backend


FIXTURE = Path(__file__).parent / "sample_wtr.csv"


@pytest.fixture
def database(tmp_path):
    db = tmp_path / "licences.sqlite"
    backend.initialize_database(db)
    assert backend.import_csv(FIXTURE, db) == 20
    return db


def test_real_schema_frequency_and_status(database):
    assert backend.database_status(database)[0] == 20
    assert backend.database_status(database)[1]
    rows, total = backend.query_licences(database, {"licence_number": "L001"})
    assert total == 1
    assert (rows[0]["licensee"], rows[0]["sector"], rows[0]["site"], rows[0]["emission"]) == (
        "Alpha Radio", "Business Radio", "Greenwich", "11K0F3E"
    )
    assert rows[0]["frequency_mhz"] == pytest.approx(145.5)
    assert rows[0]["latitude"] == pytest.approx(51.4778)
    assert json.loads(rows[0]["raw_json"])["TCS_NAME"] == "Test A"
    row = backend.query_licences(database, {"licence_number": "L009"})[0][0]
    assert row["frequency_mhz"] == pytest.approx(29116.5)
    assert row["latitude"] is None
    assert "Business Radio" in backend.list_sectors(database)
    with sqlite3.connect(database) as db:
        indexes = {r[1] for r in db.execute("PRAGMA index_list(licences)")}
    assert {"licences_latitude", "licences_longitude", "licences_licensee"} <= indexes


def test_generic_headers_units_and_ngr(tmp_path):
    db = tmp_path / "a.db"
    path = tmp_path / "generic.csv"
    path.write_text(
        "Frequency kHz,Licence Number,Grid Reference,Licensee\n"
        "145500,ABC,TQ 38890 77320,Example\n"
        "156800 kHz,DEF,invalid,Other\n", encoding="utf-8"
    )
    backend.import_csv(path, db)
    rows, total = backend.query_licences(db, {})
    assert total == 2
    assert [r["frequency_mhz"] for r in rows] == pytest.approx([145.5, 156.8])
    assert rows[0]["latitude"] == pytest.approx(51.4778, abs=0.0001)
    assert rows[1]["latitude"] is None


@pytest.mark.parametrize("product,emission", [
    ("Licence Product", "Emission / Bandwidth"),
    ("License Product", "Bandwidth"),
    ("Product", "Channel_Width"),
])
def test_product_and_bandwidth_aliases(tmp_path, product, emission):
    db = tmp_path / "aliases.db"
    path = tmp_path / "aliases.csv"
    path.write_text(f"Frequency,{product},{emission}\n145.5,Radio,12.5 kHz\n", encoding="utf-8")
    backend.import_csv(path, db)
    row = backend.query_licences(db, {})[0][0]
    assert row["sector"] == "Radio"
    assert row["emission"] == "12.5 kHz"


def test_conversion_and_distance():
    lat, lon = backend.ngr_to_wgs84("TQ 38890 77320")
    assert lat == pytest.approx(51.4778, abs=0.0001)
    assert lon == pytest.approx(-0.0014, abs=0.0001)
    assert backend.bng_to_wgs84(538890, 177320) == pytest.approx((lat, lon))
    assert backend.haversine_miles(51.5074, -0.1278, 48.8566, 2.3522) == pytest.approx(213.6, abs=.5)
    assert backend.haversine_miles(0, 0, 0, 0) == 0
    for bad in ("II123456", "TQ123", "ZZ123456"):
        with pytest.raises(ValueError):
            backend.ngr_to_wgs84(bad)


def test_search_pagination_sort_and_security(database):
    rows, total = backend.query_licences(database, {"min_frequency": 160, "max_frequency": 160.9},
                                         limit=3, offset=2, sort="frequency_mhz", descending=True)
    assert total == 10
    assert [r["frequency_mhz"] for r in rows] == pytest.approx([160.7, 160.6, 160.5])
    assert backend.query_licences(database, {"frequency": 145.5, "tolerance": .01})[1] == 3
    assert backend.query_licences(database, {"licensee": "%"})[1] == 0
    assert backend.query_licences(database, {"licensee": "' OR 1=1 --"})[1] == 0
    with pytest.raises(ValueError):
        backend.query_licences(database, {}, sort="id; DROP TABLE licences")
    with pytest.raises(ValueError):
        backend.query_licences(database, {"radius_miles": 10})


def test_radius_and_unmapped(database):
    filters = {"latitude": 51.4778, "longitude": -0.0014, "radius_miles": 10}
    rows, total = backend.query_licences(database, filters, sort="distance_miles")
    assert total == 2
    assert rows[0]["licence_number"] == "L001"
    assert rows[0]["distance_miles"] == pytest.approx(0)
    filters["include_unmapped"] = True
    assert backend.query_licences(database, filters)[1] == 3


def test_radius_across_antimeridian(database):
    with sqlite3.connect(database) as db:
        db.execute("UPDATE licences SET latitude=0, longitude=-179.9 WHERE licence_number='L001'")
    rows, total = backend.query_licences(
        database, {"latitude": 0, "longitude": 179.9, "radius_miles": 20}
    )
    assert total == 1
    assert rows[0]["licence_number"] == "L001"


def test_location_cache_and_cancel(database, monkeypatch):
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            return b'{"result":{"latitude":51.5,"longitude":-0.1}}'
    calls = []
    def lookup(url, timeout):
        calls.append(url)
        return Response()
    monkeypatch.setattr(backend.urllib.request, "urlopen", lookup)
    assert backend.resolve_location(database, "SW1A 1AA") == (51.5, -0.1)
    assert backend.resolve_location(database, "sw1a1aa") == (51.5, -0.1)
    assert len(calls) == 1
    assert backend.resolve_location(database, "TQ 38890 77320")[0] == pytest.approx(51.4778, abs=.0001)
    with pytest.raises(backend.OperationCancelled):
        backend.resolve_location(database, "SW1A 1AA", cancelled=lambda: True)


def test_import_cancel_and_invalid_preserve_database(database, tmp_path):
    before = backend.database_status(database)
    # Cancel during insertion, after the count pass completes.
    state = {"counted": False, "checks": 0}
    def progress(current, total):
        if not total:
            state["counted"] = True
    def cancelled():
        if state["counted"]:
            state["checks"] += 1
        return state["checks"] == 4
    with pytest.raises(backend.OperationCancelled):
        backend.import_csv(FIXTURE, database, progress=progress, cancelled=cancelled)
    assert backend.database_status(database) == before
    bad = tmp_path / "bad.csv"
    bad.write_text("Name,Place\nA,B\n", encoding="utf-8")
    with pytest.raises(ValueError):
        backend.import_csv(bad, database)
    assert backend.database_status(database) == before


def test_counting_pass_is_cancellable(database):
    calls = []
    def cancel():
        calls.append(1)
        return len(calls) == 8
    with pytest.raises(backend.OperationCancelled):
        backend.import_csv(FIXTURE, database, cancelled=cancel)
    assert backend.database_status(database)[0] == 20


def test_chirp_export_and_clustered_map(database, tmp_path):
    out = tmp_path / "scanner.csv"
    progress = []
    assert backend.export_scanner_csv(database, {"frequency": 145.5}, out,
                                      progress=lambda a, b: progress.append((a, b))) == 3
    with out.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    assert reader.fieldnames == ["Location", "Name", "Frequency", "Duplex", "Offset", "Tone",
                                  "rToneFreq", "cToneFreq", "DtcsCode", "DtcsPolarity", "Mode", "TStep", "Skip", "Comment"]
    assert rows[0]["Frequency"] == "145.500000"
    assert rows[0]["Mode"] == "FM"
    assert rows[0]["Duplex"] == "off"
    assert rows[0]["Offset"] == "0"
    assert rows[0]["rToneFreq"] == "88.5"
    assert rows[0]["DtcsPolarity"] == "NN"
    assert progress[-1] == (3, 3)
    assert len(progress) == 1
    with sqlite3.connect(database) as db:
        db.execute("UPDATE licences SET licensee=? WHERE licence_number='L001'",
                   ("<script>alert(1)</script>`${alert(1)}`",))
    out = tmp_path / "map.html"
    assert backend.generate_map(database, {"frequency": 145.5}, out) == 3
    text = out.read_text(encoding="utf-8")
    assert "markerClusterGroup" in text
    assert "<script>alert(1)</script>" not in text
    assert "&lt;script&gt;" in text
    assert "`${alert(1)}`" not in text
    with sqlite3.connect(database) as db:
        db.execute("UPDATE licences SET licensee=? WHERE licence_number='L001'", (" =1+1",))
    backend.export_scanner_csv(database, {"licence_number": "L001"}, tmp_path / "injection.csv")
    with (tmp_path / "injection.csv").open(newline="", encoding="utf-8") as f:
        assert next(csv.DictReader(f))["Name"] == "' =1+1"


@pytest.mark.parametrize("operation", [backend.export_scanner_csv, backend.generate_map])
def test_export_cancellation_is_atomic(database, tmp_path, operation):
    output = tmp_path / "output"
    output.write_text("original", encoding="utf-8")
    state = {"checks": 0}
    def cancelled():
        state["checks"] += 1
        return state["checks"] == 4
    with pytest.raises(backend.OperationCancelled):
        operation(database, {}, output, cancelled=cancelled)
    assert output.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.glob("*.partial")) == []


@pytest.mark.parametrize("code,mode", [
    ("11K0F3E", "Analogue (FM/NFM)"), ("8K50F3E", "Analogue (FM/NFM)"), ("6K00A3E", "Analogue (AM)"),
    ("7K60FXE", "DMR"), ("7K60F7W", "DMR"), ("4K00F1E", "NXDN / dPMR"), ("8K30F1W", "NXDN / dPMR"),
    ("25K0D7W", "TETRA"), ("25K0G7W", "TETRA"), ("8K10F1E", "P25"), ("11K2F1E", "P25"),
    ("16K0F3DJN", "Analogue (FM/NFM)"), ("11K0G3EJN", "Analogue (FM/NFM)"), ("7K60FXEJN", "DMR"),
    ("4K00F1EJN", "NXDN / dPMR"), ("11K0G7WJN", "DMR"), ("12K5F1D", "Digital (Other)"), ("9K00F7W", "Digital (Other)"), ("XYZ", "XYZ"), (None, None),
])
def test_decode_mode(code, mode):
    assert backend.decode_mode(code) == mode


def test_mode_filter_column_and_csv_comment(database, tmp_path):
    rows, total = backend.query_licences(database, {"mode": "Analogue (FM/NFM)"})
    assert total and all(r["mode"] == "Analogue (FM/NFM)" for r in rows)
    rows, _ = backend.query_licences(database, {}, sort="mode")
    assert all("mode" in r for r in rows)
    out = tmp_path / "scan.csv"
    backend.export_scanner_csv(database, {"licence_number": "L001"}, out)
    with open(out, newline="", encoding="utf-8") as handle:
        assert next(csv.DictReader(handle))["Comment"] == "Mode: Analogue (FM/NFM)"


def test_mode_falls_back_to_raw_json(tmp_path):
    db = tmp_path / "raw.sqlite"
    backend.initialize_database(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO licences (frequency_mhz, licence_number, emission, raw_json) VALUES (?, ?, ?, ?)",
            (450.0, "X1", None, json.dumps({"CLASS_OF_EMISSION": "7K60FXE"})),
        )
    rows, total = backend.query_licences(db, {"mode": "DMR"})
    assert total == 1 and rows[0]["mode"] == "DMR"


def test_import_emission_aliases(tmp_path):
    src = tmp_path / "in.csv"
    src.write_text("FREQUENCY,LI_NAME,EMISSION_CODE\n145.5,L1,11K0F3E\n")
    db = tmp_path / "a.sqlite"
    backend.initialize_database(db)
    backend.import_csv(src, db)
    assert backend.query_licences(db, {})[0][0]["mode"] == "Analogue (FM/NFM)"


def test_dedupe_frequency_and_licensee(tmp_path):
    src = tmp_path / "in.csv"
    src.write_text("FREQUENCY,LICENSEE,EMISSION_CODE\n145.5,L1,11K0F3E\n145.5,L1,11K0F3E\n145.5,L2,11K0F3E\n146.0,L1,11K0F3E\n")
    db = tmp_path / "a.sqlite"
    backend.initialize_database(db)
    backend.import_csv(src, db)
    assert backend.query_licences(db, {})[1] == 4
    assert backend.query_licences(db, {"dedupe": True})[1] == 3


def test_normalise_date_formats():
    assert backend.normalise_date("2019-09-20 00:00:00") == "2019-09-20"
    assert backend.normalise_date("20/09/2019") == "2019-09-20"
    assert backend.normalise_date("2019-09-20T10:00:00") == "2019-09-20"
    assert backend.normalise_date("31/02/2019") is None
    assert backend.normalise_date("") is None


def _dated_db(tmp_path):
    csv_path = tmp_path / "dated.csv"
    csv_path.write_text(
        "Lic No,Licensee,Freq,Licence Issue Date,Last Modified\n"
        "D1,Old,145.5,2019-09-20 00:00:00,\n"
        "D2,New,146.5,01/01/2020,15/06/2024\n"
        "D3,Undated,147.5,,\n"
    )
    db = tmp_path / "dated.sqlite"
    backend.import_csv(csv_path, db)
    return db


def test_issue_date_import_filter_and_sort(tmp_path):
    db = _dated_db(tmp_path)
    rows, _ = backend.query_licences(db, {}, sort="issue_date", descending=True)
    assert [r["issue_date"] for r in rows] == ["2024-06-15", "2019-09-20", None]
    rows, total = backend.query_licences(db, {"issued_since": "2020-01-01"})
    assert total == 1 and rows[0]["licensee"] == "New"
    rows, total = backend.query_licences(db, {"issued_since": "2019-01-01", "min_frequency": 146})
    assert total == 1
    with pytest.raises(ValueError):
        backend.query_licences(db, {"issued_since": "garbage"})


def test_issue_date_migration_backfills_existing_database(tmp_path):
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE licences (id INTEGER PRIMARY KEY, frequency_mhz REAL, licensee TEXT,
                licence_number TEXT, site TEXT, ngr TEXT, emission TEXT, sector TEXT,
                latitude REAL, longitude REAL, raw_json TEXT NOT NULL);
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
        """)
        conn.execute("INSERT INTO licences (frequency_mhz, raw_json) VALUES (145.5, ?)",
                     (json.dumps({"Issue Date": "20/09/2019"}),))
    backend.initialize_database(db)
    rows, _ = backend.query_licences(db, {"issued_since": "2019-09-01"})
    assert rows[0]["issue_date"] == "2019-09-20"
