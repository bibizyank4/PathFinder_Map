"use strict";

const element = (id) => document.getElementById(id);
const token = window.location.hash.slice(1);
const map = L.map("map", { maxZoom: 22, zoomAnimation: false }).setView([54.8, 22.5], 5);
map.attributionControl.setPrefix(false);
const basemap = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxNativeZoom: 19,
  maxZoom: 22,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);
basemap.on("tileerror", () => { element("map-note").hidden = false; });
basemap.on("tileload", () => { element("map-note").hidden = true; });
L.control.scale({ imperial: false }).addTo(map);
map.getContainer().setAttribute("aria-label", "Карта вибору лісової ділянки");

const selectedStyle = { color: "#006345", weight: 3, fillColor: "#42b37b", fillOpacity: 0.25, interactive: false };
const verticesLayer = L.layerGroup().addTo(map);
const drawTools = ["rectangle", "polygon", "freehand"];
const drawInstructions = {
  rectangle: "Затисніть ліву кнопку миші та розтягніть прямокутник.",
  polygon: "Клацайте по кутах ділянки, потім натисніть «Завершити полігон».",
  freehand: "Затисніть ліву кнопку миші, обведіть ділянку й відпустіть кнопку.",
};
let rasterLayer = null;
let selectedPath = null;
let selection = null;
let mode = null;
let vertices = [];
let dragStart = null;
let drawingPointer = null;
let run = 0;
let opening = false;

async function api(path, data = {}) {
  const response = await fetch("/api/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-PathFinder-Token": token },
    body: JSON.stringify(data),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Помилка запиту.");
  return payload;
}

function note(id, message, error = false) {
  const node = element(id);
  node.textContent = message;
  node.classList.toggle("error", error);
}

function clearResults(message = "Результат з’явиться після виділення ділянки.", error = false) {
  element("total").hidden = true;
  element("total").textContent = "";
  element("metrics").hidden = true;
  element("metrics").replaceChildren();
  note("result-message", message, error);
}

function format(value, unit, places = 2) {
  if (value === null) return "Невідомо";
  return value.toLocaleString("uk-UA", {
    minimumFractionDigits: places, maximumFractionDigits: places,
  }) + " " + unit;
}

function formatArea(hectares) {
  return hectares > 0 && hectares < 0.01 ? format(hectares * 1e4, "м²") : format(hectares, "га", 4);
}

function display(result) {
  const total = result.total_volume_m3;
  note("result-message", total === null ? "Загальний запас невідомий через неповне покриття." : "Оцінка за PathFinder Vol");
  element("total").textContent = total === null ? format(result.mapped_volume_m3, "м³") : format(total, "м³");
  element("total").hidden = total === null && result.mapped_volume_m3 === null;
  const metrics = [
    ["Площа ділянки", result.parcel_area_ha, "га"],
    ["Ліс із даними", result.forest_with_data_ha, "га"],
    ["Нелісова площа", result.nonforest_ha, "га"],
    ["Без даних у растрі", result.no_data_inside_raster_ha, "га"],
    ["Поза межами растра", result.outside_raster_ha, "га"],
    ["Середній запас лісу", result.mean_forest_volume_m3_per_ha, "м³/га"],
  ];
  if (total === null && result.mapped_volume_m3 !== null) {
    note("result-message", "Запас на площі з даними. Загальний запас невідомий.");
  }
  const list = element("metrics");
  list.replaceChildren();
  for (const [label, value, unit] of metrics) {
    const row = document.createElement("div");
    row.className = "metric";
    const key = document.createElement("dt");
    key.textContent = label;
    const description = document.createElement("dd");
    description.textContent = unit === "га" ? formatArea(value) : format(value, unit);
    row.append(key, description);
    list.append(row);
  }
  list.hidden = false;
}

function setMode(tool) {
  mode = tool;
  dragStart = null;
  drawingPointer = null;
  const dragDrawing = mode === "rectangle" || mode === "freehand";
  const container = map.getContainer();
  container.classList.toggle("drawing", mode !== null);
  container.classList.toggle("drag-drawing", dragDrawing);
  if (dragDrawing) map.dragging.disable();
  else map.dragging.enable();
  for (const id of drawTools) {
    element(id).setAttribute("aria-pressed", String(mode === id));
  }
  element("finish").hidden = mode !== "polygon";
  element("finish").disabled = vertices.length < 3;
  element("clear").hidden = !selection && mode === null;
}

function clearSelection() {
  run += 1;
  if (selection) selection.remove();
  selection = null;
  vertices = [];
  verticesLayer.clearLayers();
  setMode(null);
  clearResults();
  note("draw-note", selectedPath ? "Наблизьте місце й виберіть спосіб виділення." : "Відкрийте GeoTIFF і наблизьте місце на карті.");
}

function draw(tool) {
  if (!selectedPath) return;
  clearSelection();
  setMode(tool);
  note("draw-note", drawInstructions[tool]);
}

function roughArea(points) {
  const radians = Math.PI / 180;
  let sum = 0;
  for (let index = 0; index < points.length; index++) {
    const a = points[index], b = points[(index + 1) % points.length];
    sum += (b.lng - a.lng) * radians * (Math.sin(a.lat * radians) + Math.sin(b.lat * radians));
  }
  return Math.abs(sum) * 6371008.8 ** 2 / 20000;
}

async function calculateSelection() {
  setMode(null);
  verticesLayer.clearLayers();
  const currentRun = ++run;
  clearResults("Розрахунок…");
  try {
    const result = await api("calculate", { geometry: selection.toGeoJSON(false).geometry, path: selectedPath });
    if (currentRun !== run) return;
    display(result);
    note("draw-note", "Ділянку виділено. Щоб вибрати іншу, знову натисніть інструмент.");
  } catch (error) {
    if (currentRun !== run) return;
    clearResults(error.message, true);
    note("draw-note", "Спробуйте виділити ділянку ще раз.");
  }
}

async function openRaster(endpoint, path) {
  if (opening) return;
  opening = true;
  element("pick").disabled = element("open").disabled = true;
  note("file-note", endpoint === "pick" ? "Виберіть файл у системному вікні." : "Зчитування геоприв’язки…");
  try {
    const data = await api(endpoint, { path });
    if (data.cancelled) {
      note("file-note", "");
      return;
    }
    if (rasterLayer) rasterLayer.remove();
    selectedPath = data.path;
    clearSelection();
    element("file-path").value = data.path;
    element("source").textContent = data.filename;
    rasterLayer = L.geoJSON(data.footprint, {
      interactive: false,
      style: { color: "#41667b", weight: 2, dashArray: "6 5", fillOpacity: 0 },
    }).addTo(map);
    map.fitBounds(rasterLayer.getBounds(), { padding: [24, 24], maxZoom: 17 });
    for (const id of [...drawTools, "fit"]) element(id).disabled = false;
    note("file-note", "Пунктир показує межі GeoTIFF.");
  } catch (error) {
    note("file-note", error.message, true);
  } finally {
    opening = false;
    element("pick").disabled = element("open").disabled = false;
  }
}

map.on("click", (event) => {
  if (mode !== "polygon") return;
  const point = event.latlng;
  if (vertices.some((vertex) => vertex.equals(point))) return;
  vertices.push(point);
  L.circleMarker(point, { radius: 4, color: "#006345", fillColor: "#fff",
    fillOpacity: 1, weight: 2, interactive: false }).addTo(verticesLayer);
  if (selection) selection.remove();
  selection = (vertices.length < 3 ? L.polyline(vertices, selectedStyle) : L.polygon(vertices, selectedStyle)).addTo(map);
  const canFinish = vertices.length >= 3;
  element("finish").disabled = !canFinish;
  if (canFinish) note("draw-note", `Орієнтовна площа — ${formatArea(roughArea(vertices))}. Завершіть полігон, щоб порахувати запас.`);
});

const container = map.getContainer();
container.addEventListener("pointerdown", (event) => {
  if (drawingPointer !== null || (mode !== "rectangle" && mode !== "freehand")
      || event.button !== 0 || event.target.closest(".leaflet-control")) return;
  drawingPointer = event.pointerId;
  container.setPointerCapture(drawingPointer);
  dragStart = map.mouseEventToLatLng(event);
  if (mode === "freehand") vertices = [dragStart];
});
container.addEventListener("pointermove", (event) => {
  if (!dragStart || drawingPointer !== event.pointerId) return;
  const point = map.mouseEventToLatLng(event);
  if (mode === "freehand") {
    const last = map.latLngToContainerPoint(vertices.at(-1));
    if (last.distanceTo(map.latLngToContainerPoint(point)) < 4) return;
    vertices.push(point);
    if (selection) selection.setLatLngs(vertices);
    else selection = L.polygon(vertices, selectedStyle).addTo(map);
    if (vertices.length >= 3) note("draw-note", `Орієнтовна площа — ${formatArea(roughArea(vertices))}.`);
    return;
  }
  const bounds = L.latLngBounds(dragStart, point);
  if (selection) selection.setBounds(bounds);
  else selection = L.rectangle(bounds, selectedStyle).addTo(map);
  const corners = [bounds.getSouthWest(), bounds.getSouthEast(), bounds.getNorthEast(), bounds.getNorthWest()];
  note("draw-note", `Орієнтовна площа — ${formatArea(roughArea(corners))}.`);
});
container.addEventListener("pointerup", (event) => {
  if (!dragStart || drawingPointer !== event.pointerId) return;
  const end = map.mouseEventToLatLng(event);
  if (mode === "freehand") {
    if (!end.equals(vertices[0]) && !end.equals(vertices.at(-1))) vertices.push(end);
    if (vertices.length < 3 || roughArea(vertices) === 0) {
      draw("freehand");
      return;
    }
    if (selection) selection.setLatLngs(vertices);
    else selection = L.polygon(vertices, selectedStyle).addTo(map);
    calculateSelection();
    return;
  }
  const startPixel = map.latLngToContainerPoint(dragStart);
  const endPixel = map.latLngToContainerPoint(end);
  if (Math.abs(startPixel.x - endPixel.x) < 3 || Math.abs(startPixel.y - endPixel.y) < 3) {
    draw("rectangle");
    return;
  }
  const bounds = L.latLngBounds(dragStart, end);
  if (selection) selection.setBounds(bounds);
  else selection = L.rectangle(bounds, selectedStyle).addTo(map);
  calculateSelection();
});
container.addEventListener("pointercancel", (event) => {
  if (drawingPointer === event.pointerId) draw(mode);
});

element("pick").addEventListener("click", () => openRaster("pick"));
element("path-form").addEventListener("submit", (event) => {
  event.preventDefault();
  openRaster("open", element("file-path").value);
});
for (const tool of drawTools) element(tool).addEventListener("click", () => draw(tool));
element("finish").addEventListener("click", calculateSelection);
element("clear").addEventListener("click", clearSelection);
element("fit").addEventListener("click", () => rasterLayer && map.fitBounds(rasterLayer.getBounds(), { padding: [24, 24], maxZoom: 17 }));
element("location-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const parts = element("location").value.trim().split(/[\s,]+/);
  const [latitude, longitude] = parts.map(Number);
  if (parts.length !== 2 || !parts.every(Boolean) || !(Math.abs(latitude) <= 85 && Math.abs(longitude) <= 180)) {
    note("draw-note", "Введіть широту й довготу в градусах, наприклад 56.481439, 23.376058.", true);
    return;
  }
  map.setView([latitude, longitude], 17, { animate: false });
  note("draw-note", selectedPath ? "Виберіть спосіб виділення ділянки." : "Спочатку відкрийте GeoTIFF.");
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && mode) clearSelection();
});

api("start").then(({ initialFile }) => {
  if (initialFile) openRaster("open", initialFile);
}).catch((error) => note("file-note", error.message, true));
