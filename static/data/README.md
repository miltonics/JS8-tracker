# Offline basemap

`basemap.json` is GeoJSON with three features: `land`, `borders` (country borders)
and `states` (US state borders). It draws under the OpenStreetMap tiles and is
what you see when there is no internet.

Source data: Natural Earth (public domain) via the `world-atlas` npm package, and
US Census cartographic boundaries (public domain) via `us-atlas`. Coordinates are
rounded to 2 decimals (about 1 km). Rebuild with `tools/build_basemap.js`.

Limits: Canadian provinces and lake shapes are not included. The Great Lakes show
only as shorelines drawn from the US state boundaries.
