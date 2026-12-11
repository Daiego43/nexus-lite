const byId = (id) => document.getElementById(id);
const map = byId("map");
const form = byId("new-mission");
const notice = byId("notice");
const number = new Intl.NumberFormat("en", { maximumFractionDigits: 1 });
const robotStatuses = {
  IDLE: "Idle",
  TO_PICKUP: "To pickup",
  LOADING: "Loading",
  TO_DROP: "To drop-off",
  UNLOADING: "Unloading",
  TO_CHARGER: "To charger",
  CHARGING: "Charging",
  ERROR: "Error",
};
const missionStatuses = {
  PENDING: "Pending",
  ASSIGNED: "Assigned",
  IN_PROGRESS: "In progress",
  DONE: "Done",
  CANCELLED: "Cancelled",
  FAILED: "Failed",
};
const stationTypes = { pickup: "Pickup", dropoff: "Drop-off", charger: "Charging" };
const cellSize = 40;
let mapSignature;
let missionSignature;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function prepareMap(data) {
  const width = data.width * cellSize;
  const height = data.height * cellSize;
  map.setAttribute("viewBox", `0 0 ${width} ${height}`);
  byId("dimensions").textContent = `${data.width} × ${data.height} cells`;
  const grid = svg("pattern", { id: "grid", width: cellSize, height: cellSize, patternUnits: "userSpaceOnUse" });
  grid.append(svg("path", { d: `M ${cellSize} 0 H 0 V ${cellSize}`, class: "grid-line" }));
  const defs = svg("defs", {});
  defs.append(grid);
  map.replaceChildren(defs, svg("rect", { width: width, height: height, fill: "url(#grid)" }));
  for (const station of data.stations) {
    const { x, y } = station.position;
    const group = svg("g", { transform: `translate(${x * cellSize} ${y * cellSize})`, class: station.type });
    group.append(
      svg("title", {}, `${stationTypes[station.type]} ${station.id}`),
      svg("rect", { x: 2, y: 2, width: 36, height: 36, rx: 5, class: "station" }),
      svg("text", { x: 5, y: 13, class: "station-label" }, station.id),
    );
    map.append(group);
  }
  const charger = data.stations.find(({ type }) => type === "charger");
  for (const { x, y } of data.charging_slots ?? []) {
    if (x === charger.position.x && y === charger.position.y) continue;
    const bay = svg("g", { transform: `translate(${x * cellSize} ${y * cellSize})`, class: "charger" });
    bay.append(
      svg("title", {}, "C1 · Second charging bay"),
      svg("rect", { x: 2, y: 2, width: 36, height: 36, rx: 5, class: "station" }),
      svg("text", { x: 5, y: 13, class: "station-label" }, "C1"),
    );
    map.append(bay);
  }
  map.append(svg("g", { id: "map-robots" }));

  for (const [name, type] of [["origin", "pickup"], ["destination", "dropoff"]]) {
    const options = data.stations.filter((station) => station.type === type);
    form.elements[name].replaceChildren(...options.map(({ id }) => new Option(id, id)));
  }
}

function renderRobots(robots) {
  const cells = new Map();
  for (const robot of robots) {
    const { x, y } = robot.position;
    const key = `${x},${y}`;
    if (!cells.has(key)) cells.set(key, []);
    cells.get(key).push(robot);
  }
  const markers = [];
  for (const occupants of cells.values()) {
    occupants.forEach((robot, i) => {
      const { x, y } = robot.position;
      const alone = occupants.length === 1;
      const cx = x * cellSize + (alone ? 22 : 8 + (i % 3) * 12);
      const cy = y * cellSize + (alone ? 25 : 20 + Math.floor(i / 3) * 12);
      const group = svg("g", { class: `map-robot status-${robot.status}`, "data-robot": robot.id });
      group.append(
        svg("title", {}, `${robot.id} · ${robotStatuses[robot.status]} · ${number.format(robot.battery)} %`),
        svg("circle", { cx, cy, r: alone ? 12 : 7 }),
        svg("text", { x: cx, y: cy, class: alone ? "robot-label" : "robot-label small" }, robot.id),
      );
      markers.push(group);
    });
  }
  byId("map-robots").replaceChildren(...markers);
}

function renderRobotDetails(robots, missions) {
  const missionsById = new Map(missions.map((mission) => [mission.id, mission]));
  byId("robots").replaceChildren(...robots.map((robot) => {
    const row = element("li", undefined, `robot status-${robot.status}`);
    const header = element("div", undefined, "robot-header");
    const battery = element("span", `${number.format(robot.battery)} %`, "battery");
    header.append(element("strong", robot.id), element("span", robotStatuses[robot.status]), battery);
    const level = element("progress");
    level.max = 100;
    level.value = robot.battery;
    level.setAttribute("aria-label", `Battery for ${robot.id}`);
    const mission = missionsById.get(robot.mission_id);
    const position = `(${robot.position.x}, ${robot.position.y})`;
    const details = mission ? `${mission.origin} → ${mission.destination} · ${position}` : position;
    row.append(header, level, element("small", details));
    return row;
  }));
}

function renderMissions(missions) {
  const signature = JSON.stringify(missions);
  if (signature === missionSignature) return;
  missionSignature = signature;
  byId("no-missions").hidden = missions.length > 0;
  byId("mission-table").hidden = missions.length === 0;
  byId("missions").replaceChildren(...missions.slice().reverse().map((mission) => {
    const row = element("tr");
    row.append(element("td", mission.id, "mission-id"));
    const values = [
      `${mission.origin} → ${mission.destination}`, mission.priority, missionStatuses[mission.status], mission.robot_id ?? "—",
    ];
    for (const value of values) row.append(element("td", value));
    const action = element("td");
    if (["PENDING", "ASSIGNED"].includes(mission.status)) {
      const button = element("button", "Cancel", "secondary");
      button.type = "button";
      button.dataset.mission = mission.id;
      action.append(button);
    }
    row.append(action);
    return row;
  }));
}

async function request(url, options = {}) {
  const response = await fetch(url, { signal: AbortSignal.timeout(3000), ...options });
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map(({ loc, msg }) => `${loc.at(-1)}: ${msg}`).join(". ")
      : data.detail;
    throw new Error(detail || "The request failed");
  }
  return data;
}

function connection(active) {
  byId("connection").textContent = active ? "Live" : "Disconnected · retrying";
  byId("connection").classList.toggle("active", active);
  byId("create").disabled = !active;
}

function renderState(status) {
  const signature = JSON.stringify(status.map);
  if (signature !== mapSignature) {
    prepareMap(status.map);
    mapSignature = signature;
  }
  renderRobots(status.robots);
  renderRobotDetails(status.robots, status.missions);
  renderMissions(status.missions);
  byId("clock").textContent = `${status.second} s`;
  connection(true);
}

async function send(button, url, options) {
  notice.hidden = true;
  button.disabled = true;
  try {
    await request(url, options);
  } catch (error) {
    notice.hidden = false;
    notice.textContent = error.message;
  } finally {
    button.disabled = !byId("connection").classList.contains("active");
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(form));
  data.priority = Number(data.priority);
  send(byId("create"), "/api/missions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
});

byId("missions").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-mission]");
  if (button) send(button, `/api/missions/${encodeURIComponent(button.dataset.mission)}`, { method: "DELETE" });
});

const events = new EventSource("/api/events");
events.addEventListener("state", (event) => renderState(JSON.parse(event.data)));
events.addEventListener("unavailable", () => connection(false));
events.addEventListener("error", () => connection(false));
