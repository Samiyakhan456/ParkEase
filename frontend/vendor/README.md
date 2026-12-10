# Vendored third-party files (spec 15.1: the app runs without a CDN)

Downloaded 2026-12-11 from the npm registry; each tarball matched the registry's sha512
integrity value. Only the built files and the licences are kept, unmodified.

- leaflet 1.9.4 (BSD-2-Clause): https://registry.npmjs.org/leaflet/-/leaflet-1.9.4.tgz
- leaflet.markercluster 1.5.3 (MIT): https://registry.npmjs.org/leaflet.markercluster/-/leaflet.markercluster-1.5.3.tgz
- jsqr 1.4.0 (Apache-2.0), added in Gate 6 for the scanner camera where the browser has no
  BarcodeDetector: https://registry.npmjs.org/jsqr/-/jsqr-1.4.0.tgz (`dist/jsQR.js`; it uses
  no `eval`, so it runs under the CSP)

SHA-256 of each file:

```
53e8dc25862014e4324741ca18fbe3611e11d42ef69f59f86ea8c5389647d4cb  ./leaflet/LICENSE
066daca850d8ffbef007af00b06eac0015728dee279c51f3cb6c716df7c42edf  ./leaflet/images/layers-2x.png
1dbbe9d028e292f36fcba8f8b3a28d5e8932754fc2215b9ac69e4cdecf5107c6  ./leaflet/images/layers.png
00179c4c1ee830d3a108412ae0d294f55776cfeb085c60129a39aa6fc4ae2528  ./leaflet/images/marker-icon-2x.png
574c3a5cca85f4114085b6841596d62f00d7c892c7b03f28cbfa301deb1dc437  ./leaflet/images/marker-icon.png
264f5c640339f042dd729062cfc04c17f8ea0f29882b538e3848ed8f10edb4da  ./leaflet/images/marker-shadow.png
a7837102824184820dfa198d1ebcd109ff6d0ff9a2672a074b9a1b4d147d04c6  ./leaflet/leaflet.css
db49d009c841f5ca34a888c96511ae936fd9f5533e90d8b2c4d57596f4e5641a  ./leaflet/leaflet.js
c6596eb7be8581c18be736c846fb9173b69eccf6ef94c5135893ec56bd92ba08  ./jsqr/LICENSE
bc40c8a15196236b2314db0856f72ca0b49980cd5413b8c852a7349f5fee0859  ./jsqr/jsQR.js
3133dacd38250bd1f524d8166cc60a016a382522e062fce143691c65bf5e4b3d  ./markercluster/LICENSE
614dea0a98ff3f4ead74f04918f6b1d1b9ba435c25b5fc23b21a394d1e3e4d87  ./markercluster/MarkerCluster.css
1e4e1d22972a3926f48598e0caf14e3fe7049835d428a344fed4f9e3665b3508  ./markercluster/leaflet.markercluster.js
```
