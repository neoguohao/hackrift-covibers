const {stops, key} = JSON.parse(document.querySelector("#tracking-data").textContent);
const storageKey = `wastematch-collection:${key}`;
const coordinates = stops.map(stop => [stop.lat, stop.lon]);
const finish = stops.at(-1).elapsed;
const start = document.querySelector("#tracking-start");
const pause = document.querySelector("#tracking-pause");
const restart = document.querySelector("#tracking-restart");
const clock = document.querySelector("#tracking-clock");
const status = document.querySelector("#tracking-status");
const stopStatuses = document.querySelectorAll("[data-stop-status]");
let elapsed = 0;
let started = null;
let timer = null;
let truck = null;

try {
    const saved = Number(sessionStorage.getItem(storageKey));
    if (Number.isFinite(saved)) elapsed = Math.min(finish, Math.max(0, saved));
} catch {
    // Playback remains available if browser storage is disabled.
}

if (poolMap) {
    L.polyline(coordinates, {color: "#1c4937", dashArray: "6 6"}).addTo(poolMap);
    truck = L.marker(coordinates[0], {
        title: "Simulated recycler truck",
        zIndexOffset: 1000,
        icon: L.divIcon({className: "pool-truck", html: "🚚", iconSize: [26, 26]}),
    }).addTo(poolMap);
}

function renderProgress() {
    const complete = stops.filter(stop => elapsed >= stop.elapsed).length;
    const state = complete === stops.length ? "Simulated collection complete"
        : started !== null ? "Simulated truck en route"
        : elapsed ? "Simulated playback paused" : "Scheduled collection";
    const message = `${state}. ${complete} of ${stops.length} simulated pickups complete.`;
    if (status.textContent.trim() !== message) status.textContent = message;
    const minutes = Math.floor(stops.at(-1).arrival - (finish - elapsed) * 5 / stops[0].elapsed);
    clock.textContent = [Math.floor(minutes / 60), minutes % 60]
        .map(value => String(value).padStart(2, "0")).join(":");
    stopStatuses.forEach((element, index) => {
        const label = index < complete ? "Simulated pickup complete" : "Scheduled";
        if (element.textContent !== label) element.textContent = label;
    });
    if (truck) {
        const next = Math.min(complete, stops.length - 1);
        const previous = Math.max(0, complete - 1);
        const fraction = complete === 0 || elapsed === finish ? 0
            : (elapsed - stops[previous].elapsed) / (stops[next].elapsed - stops[previous].elapsed);
        truck.setLatLng(coordinates[previous].map((value, axis) =>
            value + fraction * (coordinates[next][axis] - value)));
    }
    start.disabled = started !== null || elapsed === finish;
    start.textContent = elapsed && elapsed < finish ? "Resume" : "Start";
    pause.disabled = started === null;
}

function saveProgress() {
    try {
        sessionStorage.setItem(storageKey, String(elapsed));
    } catch {
        // The current page can still play the simulation.
    }
}

function stopPlayback() {
    clearInterval(timer);
    started = null;
}

function tick() {
    elapsed = Math.min(finish, performance.now() - started);
    if (elapsed === finish) {
        stopPlayback();
        saveProgress();
    }
    renderProgress();
}

start.addEventListener("click", () => {
    started = performance.now() - elapsed;
    timer = setInterval(tick, 100);
    renderProgress();
});
function pausePlayback() {
    if (started === null) return;
    elapsed = Math.min(finish, performance.now() - started);
    stopPlayback();
    saveProgress();
    renderProgress();
}

pause.addEventListener("click", pausePlayback);
window.addEventListener("pagehide", pausePlayback);
restart.addEventListener("click", () => {
    stopPlayback();
    elapsed = 0;
    saveProgress();
    renderProgress();
});
document.querySelector("#tracking-controls").hidden = false;
renderProgress();
