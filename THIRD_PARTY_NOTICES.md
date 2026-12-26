# Third-party notices

WTR Browser itself is licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE). It uses the following
third-party software and services, which keep their own licences and terms.

## Software

| Component | Licence | Use |
| --- | --- | --- |
| [PySide6 / Qt for Python](https://doc.qt.io/qtforpython-6/) | LGPL-3.0-only (also offered under GPL-2.0/GPL-3.0 or commercial terms) | Desktop user interface |
| [folium](https://github.com/python-visualization/folium) | MIT | Browser map generation |
| [bng-latlon](https://pypi.org/project/bng-latlon/) | MIT | Grid reference conversion |
| [requests](https://github.com/psf/requests) | Apache-2.0 | HTTP requests |
| [PyInstaller](https://pyinstaller.org/) | GPL-2.0-or-later with bootloader exception | Building the Windows executable only |
| [pytest](https://pytest.org/) | MIT | Tests only |

PySide6 and Qt are used under the LGPL-3.0. The Windows executable bundles Qt
libraries; the LGPL-3.0 text is at <https://www.gnu.org/licenses/lgpl-3.0.html>
and Qt source is available from <https://download.qt.io/>. You may replace the
bundled Qt libraries with your own modified version in accordance with that
licence, for example by running the application from source (see the README).

Full licence texts for each component are available from the project links
above and in the installed packages' metadata.

## Data and services

- **Ofcom Wireless Telegraphy Register**: not distributed with this project.
  Users download it from Ofcom and remain responsible for complying with
  Ofcom's terms and any applicable licence conditions.
  `tests/sample_wtr.csv` is synthetic test data.
- **[postcodes.io](https://postcodes.io/)**: used for postcode lookups, subject
  to its terms. Postcode data derives from Ordnance Survey and Royal Mail
  sources; see the postcodes.io site for attribution requirements.
- **Map tiles** (used only in the browser maps, each with their own terms):
  - CARTO Positron and Dark Matter basemaps, © OpenStreetMap contributors,
    © CARTO. CARTO's free basemaps are intended for noncommercial use.
  - Esri World Imagery, © Esri and its data providers, subject to Esri's
    terms of use.
  - OpenStreetMap data is © OpenStreetMap contributors, available under the
    [ODbL](https://www.openstreetmap.org/copyright).
