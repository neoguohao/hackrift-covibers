const mapElement = document.querySelector("#pool-map");
const mapStatus = document.querySelector("#pool-map-status");
const mapData = document.querySelector("#pool-map-data");
let poolMap = null;
function leafletStylesAvailable() {
    const probe = document.createElement("div");
    probe.className = "leaflet-pane";
    mapElement.append(probe);
    const styled = getComputedStyle(probe).position === "absolute";
    probe.remove();
    return styled;
}

if (window.L && leafletStylesAvailable()) {
    const scenario = JSON.parse(mapData.textContent);
    mapElement.hidden = false;
    const map = L.map(mapElement, {scrollWheelZoom: false});
    poolMap = map;
    const bounds = L.latLngBounds([[scenario.lat, scenario.lon]]);

    function addPoint(lat, lon, label, detail, kind, symbol = "") {
        const icon = L.divIcon({
            className: `pool-marker pool-marker-${kind}`,
            iconSize: [20, 20],
            html: symbol,
        });
        const popup = document.createElement("div");
        const title = document.createElement("strong");
        const description = document.createElement("p");
        title.textContent = label;
        description.textContent = detail;
        popup.append(title, description);
        L.marker([lat, lon], {icon, title: label}).addTo(map).bindPopup(popup, {maxWidth: 180});
        bounds.extend([lat, lon]);
    }

    for (const outlet of scenario.outlet_details) {
        const associated = outlet.id && outlet.id === mapElement.dataset.associatedOutlet;
        const label = associated ? `${outlet.name} · Associated sample outlet` : outlet.name;
        addPoint(outlet.lat, outlet.lon, label, `${outlet.area} · ${outlet.kg} kg`,
            associated ? "associated" : "outlet", associated ? "A" : "");
    }
    const readiness = scenario.ready ? "Minimum met" : "Below minimum";
    addPoint(scenario.lat, scenario.lon, `Pool area · ${scenario.location} · ${readiness}`,
        "Geographical centre of the pool. Waste is collected at the outlets.",
        scenario.ready ? "ready" : "below", scenario.ready ? "✓" : "!");
    map.fitBounds(bounds, {padding: [24, 24], maxZoom: 14});

    const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    });
    let tileFailed = false;
    tiles.on("loading", () => {
        tileFailed = false;
        mapStatus.textContent = "Loading map tiles…";
        mapStatus.hidden = false;
    });
    tiles.on("tileerror", () => {
        tileFailed = true;
        mapStatus.textContent = "Some map tiles are unavailable. Use the collection summary for locations.";
    });
    tiles.on("load", () => {
        mapStatus.hidden = !tileFailed;
    });
    tiles.addTo(map);
}
