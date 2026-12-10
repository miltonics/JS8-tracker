# Vendored front-end libraries

Bundled so the UI loads with no internet (field and grid-down use).

| Library | Version | License | Source |
|---|---|---|---|
| Leaflet | 1.9.4 | BSD-2-Clause | npm `leaflet@1.9.4`, dist/ (source map line removed from leaflet.js) |
| D3 | 7.8.5 | ISC | npm `d3@7.8.5`, dist/d3.min.js |

Map tiles are not bundled. They still come from OpenStreetMap when online.
