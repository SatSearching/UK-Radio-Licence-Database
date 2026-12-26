# WTR Browser

A Windows desktop browser for Ofcom Wireless Telegraphy Register (WTR) CSV
data. Import a dataset into a local SQLite database, search and filter licences,
inspect the original fields, export results, and view mapped sites.

## Download and start

1. Download `WTR-Browser.exe` from the latest
   [GitHub Release](https://github.com/SatSearching/UK-Radio-Licence-Database/releases)
   and run it on Windows. The executable does not require Python.
2. Obtain the free Wireless Telegraphy Register CSV from the
   [Ofcom spectrum information portal](https://www.ofcom.org.uk/spectrum/frequencies/spectrum-information-portal)
   under **Spectrum information portal data files**. Ofcom also links directly
   to its [WTR CSV](https://static.ofcom.org.uk/static/radiolicensing/html/register/WTR.csv).
3. Use **Import Ofcom WTR CSV** and select the downloaded CSV. Imports can take
   time for large files; use the progress and cancel controls if needed.
4. Apply frequency, text, product or location filters. Enter a UK postcode or
   National Grid Reference and a radius for local results. Save a home postcode
   and radius to restore them next time. Include unmapped licences explicitly
   if UK-wide assignments should also appear in radius searches.
5. Select a row to inspect the original Ofcom fields. Export filtered results
   as scanner CSV or open a clustered map in your browser.

Data is stored locally in the user's application data directory. Postcodes are
looked up using [postcodes.io](https://postcodes.io/) and cached locally for
subsequent offline use; a new postcode requires an internet connection. Map
tiles and browser-based maps also require internet access. CSV columns and
coverage can change between Ofcom releases; inspect raw fields and verify
frequency, mode and licensing details before using exported data. Scanner CSV
uses CHIRP-style columns, defaults to receive-only (`Duplex` off), FM and a
12.5 kHz tuning step, and does not infer a mode from Ofcom emissions. Review
and adjust those defaults for each channel; other scanner applications may
require additional field mapping.

## Run from source

Requires Python 3.11 or newer:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Run the automated tests with `python -m pytest`. To create the Windows
executable locally:

```powershell
python -m PyInstaller --windowed --onefile --name WTR-Browser --collect-all folium app.py
```

GitHub Actions runs tests and uploads the Windows executable on pushes and pull
requests. A pushed `v*` tag also publishes the executable to a GitHub Release.

## Licence

Licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE). Personal,
hobby and other noncommercial use is permitted; commercial use is not. Ofcom
data is subject to Ofcom's own terms. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for dependency licences and
data and map-tile attributions.

## Legal & Compliance Disclaimer

* **UK Radio Law:** Exported scanner files default to receive-only (`Duplex` off), and this software does not enable transmission. Under Section 48 of the UK Wireless Telegraphy Act 2006, it is an offence to use wireless telegraphy apparatus to listen to broadcasts you are not authorised to receive (such as emergency services or private business communications) or to disclose intercepted information. Users are solely responsible for ensuring their monitoring activities comply with local laws.
* **Data Accuracy:** Ofcom WTR records are provided as-is under the Open Government Licence. Frequencies, modes, and technical parameters can change between releases and must be verified before use.
