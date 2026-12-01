// Exercise the shipped time grid and rendering with a small browser DOM/canvas double.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const code = readFileSync(new URL("../dashboard/vitapower-plan-card.js", import.meta.url), "utf8");
const paint = [];
const ctx = new Proxy({}, {
  get(object, key) {
    if (key === "fillRect") return () => paint.push(object.fillStyle);
    return key in object ? object[key] : () => {};
  }
});
function el() { return { setAttribute() {} }; }
class Element {
  attachShadow() {
    const elements = { canvas: {...el(),clientWidth:500,clientHeight:185,getContext:() => ctx}, input:el(),
      ".meta":el(), ".detail":el() };
    this.shadowRoot = { querySelector:s => elements[s], querySelectorAll:() => [el(),el()] };
  }
}
let Card;
const clockNow = Date.parse("2026-11-30T00:05:00+01:00");
class TestDate extends Date { static now() { return clockNow; } }
const world = { HTMLElement: Element, Date: TestDate, Intl, window:{devicePixelRatio:1},
  getComputedStyle: () => ({getPropertyValue:() => "#777"}),
  customElements:{get:()=>null,define:(_, c)=>{Card=c;}} };
vm.createContext(world);
vm.runInContext(code, world);
const clock = vm.runInContext('createClock("Europe/Amsterdam")', world);
for (const [day, count] of [["2026-03-29",92],["2026-11-30",96],["2026-10-25",100]]) {
  assert.equal(clock.quarters(day).length, count);
}
const day = clock.date.format(clockNow);
const start = clock.quarters(day)[0];
function slot(offset, fields) {return {
  start:new Date(start + 900000*offset).toISOString(),
  end:new Date(start + 900000*(offset+1)).toISOString(), ...fields};}
const boot = new Date(start - 60_000).toISOString();
const priceTime = new Date(start + 500).toISOString();
const states = {
  "input_text.vp_plan_session": {state:boot},
  "input_select.vp_price_source": {state:"Zonneplan"},
  "sensor.vp_prices": {last_updated:priceTime,attributes:{source:"Zonneplan", status:"ok", slots:[slot(0,{price:-0.04}),slot(1,{price:0.5})]}},
  "sensor.vp_plan": {state:"ready", attributes:{valid:true, price_source:"Zonneplan",
    session_id:boot, solve_started_at:new Date(start+1000).toISOString(),
    generated_at:new Date(start+2000).toISOString(), prices_updated_at:priceTime,
    valid_until:new Date(start+900000).toISOString(),
    slots:[slot(0,{band:"low",power_w:300}),slot(1,{band:"high",power_w:-400})]}}
};
const card = new Card();
card.setConfig({});
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
card.select(0);
assert.match(card.$(".detail").textContent, /300 W laden/);
assert.ok(paint.includes("#31ae69") && paint.includes("#f1b62f"));
card.select(1);
assert.match(card.$(".detail").textContent, /400 W ontladen/);
const valid = vm.runInContext("planForQuarter", world);
const [plan, prices, session] = ["sensor.vp_plan", "sensor.vp_prices", "input_text.vp_plan_session"].map(id => states[id]);
assert.equal(valid(plan, prices, "Zonneplan", session, start+900000), false);
for (const change of [
  {solve_started_at:boot}, {generated_at:new Date(clockNow+1000).toISOString()},
  {restored:true}, {prices_updated_at:boot}
]) assert.equal(valid({...plan, attributes:{...plan.attributes,...change}}, prices, "Zonneplan", session, clockNow), false);
states["input_text.vp_plan_session"] = {state:"pending"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.match(card.$(".detail").textContent, /geen actueel plan/);
states["input_text.vp_plan_session"] = session;
states["input_select.vp_price_source"] = {state:"Tibber (EUR)"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.match(card.$(".meta").textContent, /Wachten op een plan voor deze prijsbron/);
assert.match(card.$(".detail").textContent, /geen actueel plan/);
