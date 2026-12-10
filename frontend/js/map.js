// Leaflet helpers (spec 15.1): OpenStreetMap tiles with attribution, price pins, clustering.
// Leaflet and Leaflet.markercluster are vendored (frontend/vendor) and loaded as classic
// scripts before the page module, which is why `L` is a global here. Pins are built as
// elements with textContent: no listing text ever goes through innerHTML.

const { L } = window;

const TILES = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

export function createMap(element, { latitude, longitude, zoom, scrollWheelZoom = true }) {
  const map = L.map(element, { zoomControl: false, scrollWheelZoom }).setView([latitude, longitude], zoom);
  L.control.zoom({ position: 'bottomright' }).addTo(map);
  L.tileLayer(TILES, { maxZoom: 19, attribution: ATTRIBUTION }).addTo(map);
  return map;
}

export function pricePin(text) {
  const pin = document.createElement('span');
  pin.className = 'price-pin';
  pin.textContent = text;
  return L.divIcon({ html: pin, className: 'price-pin-icon', iconSize: null, iconAnchor: null });
}

export function placePin() {
  const pin = document.createElement('span');
  pin.className = 'place-pin';
  return L.divIcon({ html: pin, className: 'place-pin-icon', iconSize: [34, 36], iconAnchor: [17, 34] });
}

export function clusterGroup() {
  return L.markerClusterGroup({
    showCoverageOnHover: false,
    maxClusterRadius: 48,
    spiderfyDistanceMultiplier: 1.6,
    iconCreateFunction(cluster) {
      const count = document.createElement('span');
      count.className = 'pin-cluster';
      count.textContent = String(cluster.getChildCount());
      return L.divIcon({ html: count, className: 'pin-cluster-icon', iconSize: L.point(42, 42) });
    },
  });
}

// Bounds of a circle, for fitting the map to a radius search.
export function circleBounds(latitude, longitude, radiusMetres) {
  return L.latLng(latitude, longitude).toBounds(radiusMetres * 2);
}
