"use strict";
const get = id => document.getElementById(id);
const cases = get("cases");
const tolerance = 0.03;
let simulate = false;
const format = value => typeof value === "string" ? value : JSON.stringify(value, null, 2);

for (const [index, row] of replay.rows.entries()) {
  cases.add(new Option(row.id.replaceAll("_", " "), index));
  const bar = document.createElement("button");
  bar.addEventListener("click", () => {
    cases.selectedIndex = index;
    render();
  });
  get("bars").append(bar);
}

function render() {
  const key = simulate ? "withoutTotals" : "score";
  const score = replay[key];
  const failed = score < replay.floor || score < replay.baseline - tolerance;
  get("score").textContent = score.toFixed(4);
  get("verdict").textContent = failed ? "Gate failed" : "Gate passed";
  get("verdict").classList.toggle("fail", failed);
  get("toggle").textContent = simulate ? "Restore original totals" : "Simulate missing totals";
  const drop = Math.max(0, replay.baseline - score).toFixed(4);
  get("reason").textContent = simulate
    ? `Still above the ${replay.floor} floor, but down ${drop} from baseline. Only ${tolerance} allowed.`
    : `Weighted score across ${replay.rows.length} fixtures. Floor ${replay.floor}, baseline ${replay.baseline}, max drop ${tolerance}.`;
  get("count").textContent = `${replay.rows.length} of ${replay.count} cases replayed`;
  const selected = cases.selectedIndex;
  replay.rows.forEach((item, index) => {
    const bar = get("bars").children[index];
    bar.title = `${item.id} · ${item[key].toFixed(4)}`;
    bar.setAttribute("aria-label", bar.title);
    bar.setAttribute("aria-pressed", index === selected);
    bar.style.setProperty("--score", item[key] * 100 + "%");
    bar.classList.toggle("changed", item[key] !== item.score);
  });
  const row = replay.rows[selected];
  get("details").textContent = `${row.split} · weight ${row.weight} · score ${row[key].toFixed(4)}`;
  get("source").textContent = row.source || "(empty input)";
  get("prediction").textContent = simulate ? "Simulated" : "Extracted";
  const body = document.querySelector("tbody");
  body.replaceChildren();
  for (const field of row.fields) {
    const removed = simulate && "withoutTotal" in field;
    const credit = removed ? field.withoutTotal : field.score;
    const tr = body.insertRow();
    tr.classList.toggle("miss", credit < 1);
    const name = tr.insertCell();
    name.textContent = field.field;
    if (field.critical) {
      const badge = document.createElement("small");
      badge.textContent = "2×";
      name.append(badge);
    }
    tr.insertCell().textContent = format(field.expected);
    tr.insertCell().textContent = removed ? "omitted" : format(field.predicted);
    tr.insertCell().textContent = credit.toFixed(3);
  }
}
cases.addEventListener("change", render);
get("toggle").addEventListener("click", () => {
  simulate = !simulate;
  render();
});
render();
