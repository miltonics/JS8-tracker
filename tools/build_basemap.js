// Builds static/data/basemap.json for the offline map.
//
//   npm install world-atlas@2.0.2 us-atlas@3.0.1 topojson-client@3.1.0
//   node tools/build_basemap.js > static/data/basemap.json
//
// Output is GeoJSON with three features: land (polygons), borders (country
// borders) and states (US state borders). Coordinates are rounded to 2
// decimals (about 1 km). Source data: Natural Earth (public domain) and US
// Census cartographic boundaries (public domain), via world-atlas and us-atlas.
const t = require('topojson-client');
const world = require('world-atlas/countries-50m.json');
const us = require('us-atlas/states-10m.json');

const round = (c) => Array.isArray(c[0]) ? c.map(round) : [Math.round(c[0] * 100) / 100, Math.round(c[1] * 100) / 100];
const feat = (name, geom) => ({ type: 'Feature', properties: { name }, geometry: { type: geom.type, coordinates: round(geom.coordinates) } });

const out = {
  type: 'FeatureCollection',
  features: [
    feat('land', t.merge(world, world.objects.land.geometries ? world.objects.land.geometries : [world.objects.land])),
    feat('borders', t.mesh(world, world.objects.countries, (a, b) => a !== b)),
    feat('states', t.mesh(us, us.objects.states, (a, b) => a !== b)),
  ],
};
process.stdout.write(JSON.stringify(out));
