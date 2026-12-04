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
      ".chart-retry":el(), "ha-card":{classList:{toggle(){}}}, ".apex":{replaceChildren(){}},
      ".meta":el(), ".detail":el(), ".export":el(), ".current strong":el(), ".current span":el() };
    this.shadowRoot = { querySelector:s => elements[s], querySelectorAll:() => [el(),el(),el()] };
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

// Tariff eligibility alone is insufficient. The projected charge has to cover the reserve.
const opportunity = vm.runInContext("saleOpportunity", world);
const offer = {lookahead:true, power_w:-200, sale:{floor_pct:60, ac_wh_per_pct:70, automatic:true}};
assert.equal(opportunity(offer, 59), false);
assert.equal(opportunity(offer, 60), false);
assert.equal(opportunity(offer, NaN), false);
assert.equal(opportunity(offer, 65), true);
assert.equal(opportunity({...offer,power_w:100}, 90), false);
states["input_select.vp_price_source"] = {state:"Zonneplan"};
states["input_select.vp_strategy"] = {state:"Vooruit plannen"};
states["input_select.vp_netverkoop"] = {state:"Uit"};
states["input_boolean.vp_control_enabled"] = {state:"off"};
states["sensor.vp_soc"] = {state:"75"};
states["sensor.vp_prices"] = {...prices,attributes:{...prices.attributes,slots:[...prices.attributes.slots,slot(96,{price:.22})]}};
states["sensor.vp_plan"] = {...plan,attributes:{...plan.attributes,slots:[slot(0,{...offer,soc_end_pct:58}),slot(1,offer)]}};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.starts.length,192);
assert.match(card.$(".export").textContent,/Netverkoop staat uit.*1 mogelijk verkoopkwartier/);
card.select(1);
assert.match(card.$(".detail").textContent,/acculading te laag/);
states["binary_sensor.vp_netverkoop_vrijgegeven"] = {state:"on"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.granted,false);
states["input_boolean.vp_control_enabled"] = {state:"on"};
states["input_select.vp_netverkoop"] = {state:"Alleen met knop"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.granted,true);
assert.ok(paint.includes("#ac65dc"));
card.dayMode=2;
card.render();
assert.equal(card.starts.length,96);
assert.equal(card.starts[0],start+86400000);

// Exercise the real card interface with user-local price data and independently gated plan strips.
class Apex {
  setConfig(config) { this.config = config; }
}
world.customElements.get = name => name === "apexcharts-card" ? Apex : undefined;
world.document = {createElement(name) { assert.equal(name,"apexcharts-card"); return new Apex(); }};
card.dayMode = 0;
card.render();
const apex = card.apex;
assert.equal(apex.config.type,"custom:apexcharts-card");
assert.equal(apex.config.graph_span,"2880min");
assert.equal(apex.config.now.label,"Nu");
assert.equal(apex.config.series.length,8);
const shown = apex.hass.states["sensor.vp_prices"].attributes;
assert.equal(shown.vp_current_price,-0.04);
assert.equal(shown.vp_chart.price.length,194);
assert.equal(shown.vp_chart.price[0][1],-0.04);
assert.equal(shown.vp_chart.price[1][0],start+900000);
assert.equal(shown.vp_chart.price[3][1],null);
assert.equal(shown.vp_chart.soc[0][0],start+900000);
assert.equal(shown.vp_chart.soc[0][1],58);
assert.equal(apex.config.series[0].curve,"smooth");
assert.equal(apex.config.series[7].yaxis_id,"soc");
assert.equal(shown.vp_chart.offer[0][1],8.9);
assert.equal(shown.vp_chart.offer[2][1],null);
assert.equal(shown.vp_chart.sale[0][1],8.9);
assert.equal(states["sensor.vp_prices"].attributes.vp_chart,undefined);
states["input_text.vp_plan_session"] = {state:"pending"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.apex,apex);
assert.ok(apex.hass.states["sensor.vp_prices"].attributes.vp_chart.discharge.every(([,v])=>v===null));
assert.ok(apex.hass.states["sensor.vp_prices"].attributes.vp_chart.sale.every(([,v])=>v===null));
card.dayMode = 2;
card.render();
assert.equal(card.apex.config.span.offset,"+1440min");
assert.equal(card.apex.config.graph_span,"1440min");
