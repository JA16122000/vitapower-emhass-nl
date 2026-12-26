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
function el() { return {style:{}, dataset:{}, listeners:{}, setAttribute() {},
  addEventListener(name,handler,options) {this.listeners[name]={handler,options};}, replaceChildren() {}}; }
class Element {
  attachShadow() {
    const elements = { canvas: {...el(),clientWidth:500,clientHeight:185,getContext:() => ctx}, input:el(),
      ".chart-retry":el(), "ha-card":{classList:{toggle(){}}}, ".statistics":el(), ".plot":el(), ".lanes":el(), ".marker":el(), "h2":el(), ".full":el(), ".caption":el(),
      ".meta":el(), ".detail":el(), ".export":el(), ".current strong":el(), ".current span":el() };
    this.shadowRoot = { querySelector:s => elements[s], querySelectorAll:() => [el(),el(),el()] };
  }
}
let Card, Controls;
const rangeEvents = [];
const clockNow = Date.parse("2026-11-30T00:05:00+01:00");
class TestDate extends Date { static now() { return clockNow; } }
const world = { HTMLElement: Element, Date: TestDate, Intl, queueMicrotask,
  URL,
  CustomEvent:class { constructor(type,options) { this.type=type; this.detail=options.detail; } },
  window:{devicePixelRatio:1, dispatchEvent:event => rangeEvents.push(event)},
  getComputedStyle: () => ({getPropertyValue:() => "#777"}),
  requestAnimationFrame:() => 1, cancelAnimationFrame() {},
  customElements:{get:()=>null,define:(tag, c)=>{if (tag==='vitapower-plan-card') Card=c; if (tag==='vitapower-bediening') Controls=c;}} };
vm.createContext(world);
// Only import.meta is supplied by this VM boundary; the actual shipped code runs below.
const testRevision = "1234567890abcdef";
vm.runInContext(code.replaceAll("import.meta.url", JSON.stringify("https://ha.example.test/local/vitapower-plan-card.js?vp_rev="+testRevision)), world);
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
const prepared = {...plan,attributes:{...plan.attributes,
  solve_started_at:new Date(start+870000).toISOString(),
  generated_at:new Date(start+871000).toISOString()}};
assert.equal(valid(prepared,prices,"Zonneplan",session,start+900000),true);
assert.equal(valid(prepared,prices,"Zonneplan",session,start+959999),true);
assert.equal(valid(prepared,prices,"Zonneplan",session,start+960000),false);
assert.equal(valid({...prepared,attributes:{...prepared.attributes,solve_started_at:new Date(start+809000).toISOString()}},
  prices,"Zonneplan",session,start+900000),false);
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

// Exercise the Statistics Graph interface, keeping projections private to this child.
class Statistics {
  isConnected = true;
  setConfig(config) { this.config = config; }
}
world.customElements.get = name => name === "statistics-graph-chart-card" ? Statistics : undefined;
world.document = {
  createElement(name) { if (name === "statistics-graph-chart-card") return new Statistics(); return el(); },
  createDocumentFragment() { return {append(){}}; }
};
card.dayMode = 0;
card.render();
await Promise.resolve();
const chart = card.chart;
assert.equal(rangeEvents.at(-1).type,"sgc-datepicker-sync");
assert.equal(rangeEvents.at(-1).detail.group,chart.config.date_picker_group);
assert.equal(Date.parse(rangeEvents.at(-1).detail.customStart),start);
assert.equal(Date.parse(rangeEvents.at(-1).detail.customEnd),start+2*86400000);
assert.equal(chart.config.type,"custom:statistics-graph-chart-card");
assert.equal(chart.config.hours_to_show,48);
assert.equal(chart.config.graph_start,"day");
assert.equal(chart.config.card_header,"");
assert.equal(chart.config.show_now_line,true);
assert.equal(chart.config.entities.length,3);
assert.match(card.$("h2").textContent,/vandaag en morgen/);
assert.match(card.$(".caption").textContent,/inclusief belastingen en btw/);
assert.equal(card.$(".current span").textContent,"€/kWh");
const shown = chart.hass.states["sensor.vp_prices"].attributes.vp_chart;
const forecast = chart.hass.states["sensor.vp_plan"].attributes.vp_chart;
assert.equal(shown.length,193);
assert.equal(shown[0].value,-0.04);
assert.equal(Date.parse(shown[1].time),start+900000);
const transform = new Function("x",chart.config.entities[0].value_transform);
assert.equal(transform(shown[2].value),null); // A missing price is a gap, never zero.
assert.equal(transform(0),0);
assert.equal(transform(-0.04),-0.04);
assert.equal(forecast.find(p=>Date.parse(p.time)===clockNow).value,75);
assert.equal(forecast.find(p=>Date.parse(p.time)===start+900000).value,58);
assert.equal(chart.config.entities[0].smooth,true);
assert.equal(chart.config.entities[1].entity,"sensor.vp_soc");
assert.equal(chart.config.entities[2].y_axis,"secondary");
assert.ok(card.bandNodes.some(b=>b.seg.dataset.mode === "sale"));
states["binary_sensor.vp_netverkoop_vrijgegeven"] = {state:"off"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.ok(card.bandNodes.some(b=>b.seg.dataset.mode === "offer"));
assert.ok(!card.bandNodes.some(b=>b.seg.dataset.mode === "sale"));
assert.equal(states["sensor.vp_prices"].attributes.vp_chart,undefined);
assert.equal(states["sensor.vp_plan"].attributes.vp_chart,undefined);
states["input_text.vp_plan_session"] = {state:"pending"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.chart,chart);
assert.ok(chart.hass.states["sensor.vp_plan"].attributes.vp_chart.every(p=>transform(p.value)===null));
assert.equal(card.bandNodes.length,0);
const eventCount = rangeEvents.length;
card.select(40);
await Promise.resolve();
assert.equal(rangeEvents.length,eventCount); // Inspecting a quarter must not reset zoom.
card.dayMode = 2;
card.render();
await Promise.resolve();
assert.equal(Date.parse(rangeEvents.at(-1).detail.customStart),start+86400000);
assert.equal(Date.parse(rangeEvents.at(-1).detail.customEnd),start+2*86400000);
assert.equal(card.chart.config.graph_start,"tomorrow");
assert.equal(card.chart.config.hours_to_show,24);
assert.equal(Date.parse(card.chart.hass.states["sensor.vp_prices"].attributes.vp_chart[0].time),start+86400000);
card.dayMode = 1;
card.render();
await Promise.resolve();
assert.equal(Date.parse(rangeEvents.at(-1).detail.customStart),start);
assert.equal(Date.parse(rangeEvents.at(-1).detail.customEnd),start+86400000);
// The chart may stop bubbling pointer events. Capture them and move the slider/details
// without changing the saved selection or resetting the graph's time range.
const plot = card.$(".plot");
plot.getBoundingClientRect = () => ({left:100});
assert.equal(plot.listeners.pointermove.options.capture,true);
assert.equal(plot.listeners.pointerdown.options.capture,true);
card.select(40);
card.axis={x0:0,x1:960,t0:start,scale:960/(96*900000)};
const beforeHover=rangeEvents.length;
plot.listeners.pointermove.handler({type:"pointermove",pointerType:"mouse",clientX:350});
assert.equal(card.hover,25);
assert.equal(card.$("input").value,25);
assert.match(card.$(".detail").textContent,/06:15–06:30/);
assert.equal(card.selected,40);
plot.listeners.pointerleave.handler();
assert.equal(card.$("input").value,40);
await Promise.resolve();
assert.equal(rangeEvents.length,beforeHover);
for (const [date, hours] of [["2026-03-28",47],["2026-10-24",49]]) {
  const starts=[...clock.quarters(date),...clock.quarters(new Date(Date.parse(date+"T12:00:00Z")+86400000).toISOString().slice(0,10))];
  card.starts=starts;
  card.dayKey=date;
  card.renderStatistics(false,()=>false,date,date);
  await Promise.resolve();
  const range=rangeEvents.at(-1).detail;
  assert.equal(Date.parse(range.customStart),starts[0]);
  assert.equal(Date.parse(range.customEnd)-Date.parse(range.customStart),hours*3600000);
}
// Changing provider must clear prices as well as plans, even when the previous source remains in HA.
states["input_select.vp_price_source"] = {state:"Tibber (EUR)"};
card.hass = {config:{time_zone:"Europe/Amsterdam"},states};
assert.equal(card.$(".current strong").textContent,"—");
assert.ok(card.chart.hass.states["sensor.vp_prices"].attributes.vp_chart.every(p=>transform(p.value)===null));
// Losing the optional chart does not remove the working local controls and canvas.
world.customElements.get = () => undefined;
card.dayMode=1;
card.render();
assert.equal(card.$(".plot").hidden,true);

// Resource lookup preserves the installed version, rejects a different origin and tolerates bad entries.
world.URL=URL;
world.location={origin:'https://ha.example.test'};
const resource = vm.runInContext('chartResource',world);
const installed={url:'/local/community/Statistics-Graph-Chart-Card/statistics-graph-chart-card.js?v=4.09'};
assert.equal(resource([{url:'https://other.example.test'+installed.url},installed]),installed);
assert.equal(resource([{url:'https://['}]),undefined);
assert.equal(resource([{url:'/local/community/apexcharts-card/apexcharts-card.js'}]),undefined);

// A tab left open across a release reloads only after verified installed bytes
// change. Editing, conflicting reporters and denied storage must not lose work
// or cause repeated reloads. No battery service is involved in this UI update.
const updateRevision = vm.runInContext("graphUpdateRevision",world);
const newerRevision = "fedcba0987654321";
const updateState = {state:"off",attributes:{in_progress:false,update_stage:null,vitapower_graph_revision:newerRevision}};
assert.equal(updateRevision({states:{"update.renamed_release":updateState}}),newerRevision);
assert.equal(updateRevision({states:{"update.renamed_release":{...updateState,attributes:{...updateState.attributes,in_progress:true}}}}),null);
assert.equal(updateRevision({states:{"update.renamed_release":{...updateState,state:"unavailable"}}}),null);
assert.equal(updateRevision({states:{"sensor.other":updateState}}),null);
assert.equal(updateRevision({states:{"update.a":updateState,"update.b":{...updateState,attributes:{...updateState.attributes,vitapower_graph_revision:testRevision}}}}),null);
const deferred = [];
const stored = new Map();
let reloads = 0;
world.setTimeout = fn => { deferred.push(fn); return deferred.length; };
world.document.activeElement = null;
world.document.querySelectorAll = () => [];
world.window.location = {pathname:"/vitapower-accu/thuisaccu",reload(){reloads++;}};
world.window.sessionStorage = {getItem:key=>stored.get(key),setItem:(key,value)=>stored.set(key,value)};
const reloadGraph = vm.runInContext("requestGraphReload",world);
world.document.activeElement = {isContentEditable:true};
reloadGraph(newerRevision);
deferred.shift()();
assert.equal(reloads,0);
world.document.activeElement = null;
world.document.querySelectorAll = () => [{localName:"ha-adaptive-dialog",open:true}];
deferred.shift()();
assert.equal(reloads,0);
world.document.querySelectorAll = () => [{localName:"hui-root",lovelace:{editMode:true}}];
deferred.shift()();
assert.equal(reloads,0);
world.document.querySelectorAll = () => [];
deferred.shift()();
assert.equal(reloads,1);
reloadGraph(newerRevision);
deferred.shift()();
assert.equal(reloads,1);
world.window.location.pathname = "/config/automation/edit";
reloadGraph(testRevision);
deferred.shift()();
assert.equal(reloads,1);
world.window.location.pathname = "/vitapower-accu/thuisaccu";
world.window.sessionStorage.getItem = () => {throw Error("storage unavailable");};
deferred.shift()();
assert.equal(reloads,1);

// Even if a different URL registered the old constructor first, the new
// module requests one safe reload instead of silently keeping the old class.
const legacy = class {};
const legacyDeferred = [];
const legacyWorld = {...world,customElements:{get:name=>name==="vitapower-plan-card"?legacy:Controls,define(){assert.fail("redefinition");}},
  setTimeout:fn=>{legacyDeferred.push(fn);return 1;}};
legacyWorld.window.sessionStorage.getItem = key=>stored.get(key);
vm.runInNewContext(code.replaceAll("import.meta.url",JSON.stringify("https://ha.example.test/local/vitapower-plan-card.js?vp_rev="+testRevision)),legacyWorld);
assert.equal(legacyDeferred.length,1);
legacyDeferred.shift()();
assert.equal(reloads,2);

// A second element in the same module handles temporary instructions. Exercise
// the shipped form logic without contacting a running Home Assistant instance.
const request = vm.runInContext("vpRequest", world);
const shortcuts = vm.runInContext("vpShortcuts", world);
const standard = vm.runInContext("VP_SHORTCUTS", world);
const json = data => JSON.parse(JSON.stringify(data));
for (const [, init] of standard) {
  assert.deepEqual(json(request(init.kind,init)), json(init));
}
const mixed = {kind:"charge", source:"mixed", power_w:1500, minutes:30, target_pct:15, energy_kwh:.5, end_time:"17:30"};
assert.deepEqual(json(request("charge",mixed)), mixed);
for (const changed of [{power_w:15},{power_w:3690},{power_w:NaN},{power_w:""},{minutes:0},{minutes:1441},
  {target_pct:101},{energy_kwh:0},{end_time:"24:00"},{source:"surplus"},{source:"toString"}]) {
  assert.throws(() => request("charge",{...mixed,...changed}));
}
assert.throws(() => request("sell",{source:"fixed",power_w:0,minutes:15}));
assert.throws(() => request("sell",{source:"solar",power_w:0,target_pct:10}));
assert.throws(() => request("charge",{source:"mixed",power_w:0}));
assert.deepEqual(json(request("sell",{source:"solar",power_w:3000,quarter_end:true,target_pct:45})),
  {kind:"sell",source:"solar",power_w:0,quarter_end:true});
assert.deepEqual(json(shortcuts("!")), []);
const forced = {kind:"sell",source:"fixed",power_w:1200,minutes:20};
assert.deepEqual(json(shortcuts(JSON.stringify([["Thuis", {...forced, action:"start",override:true}]]))), [["Thuis",forced]]);

class Field {
  constructor() { this.value=""; this.checked=false; this.disabled=false; this.children=[]; this.options=[]; this.style={}; }
  setAttribute(key,value) {this[key]=value;}
  removeAttribute(key) {delete this[key];}
  prepend(child) {this.children.unshift(child);}
  append(...parts) {this.children.push(...parts);}
  replaceChildren(...options) {this.children=options; this.options=options;}
  reset() {for(const item of Object.values(this.elements)){item.value=""; item.checked=false;}}
  reportValidity() {return true;}
  showModal() {this.open=true;}
  close() {this.open=false;}
  querySelectorAll() {return [];}
}
const markup = vm.runInContext("VP_FORM",world);
const nodes = new Map(["form","dialog",".modes","progress",...Array.from(
  markup.matchAll(/ id="([\w-]+)"/g), m => "#"+m[1])].map(key => [key,new Field()]));
const fields = Object.fromEntries(Array.from(markup.matchAll(/ name="([\w-]+)"/g), m => [m[1],new Field()]));
nodes.get("form").elements = fields;
const get = key => { assert.ok(nodes.has(key),key); return nodes.get(key); };
world.Option = class {constructor(text,value){this.value=value;this.text=text;}};
world.document.createElement = () => new Field();
const choices = new Map();
world.window.localStorage = {getItem:key=>choices.get(key),setItem:(key,data)=>choices.set(key,data)};
Controls.prototype.attachShadow = function() {this.shadowRoot={querySelector:get};};
const actions = [];
const attrs = {soc_pct:48,minimum_pct:15,configured_pct:14,delay_s:30,wait_min:60,margin_pct:1,
  enabled:true,recovery_limit_w:800,active:false,sale_ok:false,sale_available_kwh:0,sale_price:.13,buy_price:.24};
const controlHass = extra => ({user:{id:"a"},config:{time_zone:"Europe/Amsterdam"},
  callService:async(...args)=>{actions.push(json(args));},
  states:{...states,"sensor.vp_bediening":{state:"gereed",attributes:{...attrs,...extra}}}});
const controls = new Controls();
controls.hass = controlHass();
assert.deepEqual(Array.from(controls.modes.keys()),["Automatisch","charge","Ontladen","Stand-by","sell","settings"]);
controls.modes.get("charge").onclick();
assert.equal(get("dialog").open,true);
assert.equal(actions.length,0);
assert.equal(fields.watts.value,"800");
fields.target_pct.value="60";
fields.watts.value="custom";
fields.power_w.value="760";
controls.form.oninput({target:fields.watts});
controls.hass = controlHass({soc_pct:48.4});
assert.equal(fields.power_w.value,"760");
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
  power_w:760,minutes:15,target_pct:60}]);
assert.equal(get("dialog").open,false);
controls.choose("sell");
assert.equal(fields.quarter_end.checked,true);
fields.source.value="fixed";
controls.form.oninput({target:fields.source});
assert.equal(get("#consent").hidden,false);
assert.equal(fields.watts.value,"1000");
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/risico/);
fields.override.checked=true;
fields.minutes.value="10";
controls.form.oninput({target:fields.minutes});
assert.equal(fields.override.checked,false);
fields.override.checked=true;
get("#presetName").value="Mijn 1 kW";
controls.savePreset();
assert.equal(actions.length,0);
assert.doesNotMatch([...choices.values()][0],/override|action/);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"sell",source:"fixed",power_w:1000,
  quarter_end:true,minutes:10,override:true}]);
get("#presets").children[0].children[0].onclick();
assert.equal(fields.override.checked,false);
assert.equal(actions.length,0);
get("#cancel").onclick();
controls.hass={...controlHass(),user:{id:"b"}};
assert.equal(controls.personal.length,0);
controls.choose("settings");
assert.equal(fields.minimum_pct.value,14);
assert.equal(fields.peak_floor_pct.disabled,true); // older integration during an update
assert.equal(get("#peakField").hidden,true);
fields.minimum_pct.value=15;
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"settings",minimum_pct:15,enabled:true,
  wait_min:60,delay_s:30,recovery_limit_w:800,margin_pct:1}]);

const peakHass = extra => {
  const h=controlHass({soc_pct:19.6,peak_floor_pct:20,peak_resume_pct:21,peak_allowed:false,
    peak_reason:"Piekopvang geblokkeerd bij 20% of lager. Weer mogelijk vanaf 21%.",...extra});
  h.states["input_select.vp_mode"]={state:"Automatisch"};
  h.states["input_select.vp_strategy"]={state:"Vooruit plannen"};
  h.states["input_boolean.vp_control_enabled"]={state:"on"};
  return h;
};
controls.hass=peakHass();
assert.equal(get("#peak").hidden,false);
assert.match(get("#peak").textContent,/geblokkeerd.*21%/);
controls.choose("settings");
assert.equal(fields.peak_floor_pct.value,20);
assert.equal(fields.peak_floor_pct.disabled,false);
assert.equal(get("#peakField").hidden,false);
assert.match(get("#peakPolicy").textContent,/20%.*21%.*Gepland ontladen/);
for (const invalid of ["",9,20.5,96]) {
  fields.peak_floor_pct.value=invalid;
  await controls.submit();
  assert.equal(actions.length,0);
  assert.match(get("#notice").textContent,/10 t\/m 95/);
}
fields.peak_floor_pct.value="25";
controls.form.oninput({target:fields.peak_floor_pct});
controls.hass=peakHass({soc_pct:21.2,peak_allowed:true,peak_reason:"Accustand laat piekopvang toe."});
assert.match(get("#peak").textContent,/laat piekopvang toe/);
assert.equal(fields.peak_floor_pct.value,"25");
assert.match(get("#peakPolicy").textContent,/25%.*26%/);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"settings",minimum_pct:14,enabled:true,
  peak_floor_pct:25,wait_min:60,delay_s:30,recovery_limit_w:800,margin_pct:1}]);
controls.hass=peakHass({peak_floor_pct:25,peak_resume_pct:26,enabled:false});
controls.choose("settings");
assert.equal(fields.peak_floor_pct.value,25);
assert.equal(fields.peak_floor_pct.disabled,false);
controls.hass=peakHass({peak_floor_pct:24,peak_resume_pct:25,enabled:false});
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/gewijzigd/);
get("#cancel").onclick();
for (const extra of [{peak_allowed:"true"},{peak_resume_pct:22},{peak_reason:null}]) {
  controls.hass=peakHass(extra);
  assert.match(get("#peak").textContent,/onbekend/);
}
for (const [id,state] of [["input_select.vp_mode","Laden"],["input_select.vp_strategy","Prijsbanden"],
                          ["input_boolean.vp_control_enabled","off"]]) {
  const h=peakHass();
  h.states[id]={state};
  controls.hass=h;
  assert.equal(get("#peak").hidden,true);
}
const job={...forced, active:true,id:"job1", actual_w:1032, started_ts:clockNow/1000-60,
  until_ts:clockNow/1000+1140, amount_eur:.02, progress_kwh:.14,eta_min:13.4};
controls.hass=controlHass(job);
assert.equal(get("#live").hidden,false);
assert.equal(get("#actual").textContent,"1.032 W");
assert.equal(get("#remaining").textContent,"14 min");
assert.equal(get("progress").value,5);
assert.match(get("#reading").textContent,/P1/);
get("#edit").onclick();
assert.equal(get("#change").hidden,false);
assert.equal(fields.power_w.value,1200);
controls.hass=controlHass({...job,id:"job2"});
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/gewijzigd/);
get("#cancel").onclick();
await get("#stop").onclick();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"stop"}]);
controls.hass = controlHass({last_result:{kind:"sell",finished_ts:clockNow/1000,reason:"Gestopt",progress_kwh:.24,amount_eur:.01}});
assert.match(get("#result").textContent,/Gestopt.*0,24 kWh/);
controls.hass={...controlHass(), callService:async()=>{throw Error("Beveiliging actief");}};
controls.choose("charge");
await controls.submit();
assert.equal(get("dialog").open,true);
assert.match(get("#notice").textContent,/Beveiliging actief/);
get("#cancel").onclick();
controls.hass={...controlHass(),states};
assert.equal(controls.modes.get("sell").disabled,true);
assert.match(get("#state").textContent,/niet beschikbaar/);
await controls.choose("Stand-by");
assert.deepEqual(actions.pop(),["input_select","select_option",{entity_id:"input_select.vp_mode",option:"Stand-by"}]);

// HA sets a preview *property* both in the editor and on a normal dashboard.
// Cover the first click, subsequent input events and data updates with a modal open.
assert.match(markup,/id="autoStop"[^>]*>Stopt vanzelf zodra het eerste doel is bereikt\./);
assert.match(markup,/id="submit"><\/button>\s*<button id="cancel" type="button">Sluiten/);
assert.equal(standard.at(-1)[0],"Maximaal verkopen dit kwartier");
for (const preview of [true,false]) {
  const panel=controls;
  panel.preview=preview;
  panel.hass=peakHass();
  for (const key of ["charge","sell","settings"]) {
    panel.modes.get(key).onclick();
    assert.equal(get("dialog").open,true);
    assert.equal(get("#autoStop").hidden,key!=="charge"); // no available sale surplus
    assert.equal(get("#submit").textContent,key==="settings" ? "Reserve opslaan" : "Start nu");
    if (key==="charge") assert.match(get("#preview").textContent,/0,2 kWh/);
    panel.preview=!preview;
    panel.form.oninput({target:fields.minutes});
    panel.hass=peakHass({soc_pct:19.2});
    assert.equal(panel.preview,!preview);
    get("#cancel").onclick();
    assert.equal(get("dialog").open,false);
    panel.preview=preview;
  }
  for (const shortcut of get("#presets").children) {
    // Saved shortcuts are rows, built-ins are buttons.
    if (shortcut.onclick) shortcut.onclick();
    else shortcut.children[0].onclick();
    assert.equal(get("dialog").open,true);
    get("#cancel").onclick();
  }
  assert.equal(actions.length,0);
}

// Selected mode, dispatch acknowledgement and independent AC reading are distinct.
const low=peakHass({soc_pct:14.8});
low.states["sensor.vp_regelstatus"]={state:"Rust",attributes:{measured_ac_w:-3201}};
low.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · 0 W"};
low.states["input_select.vp_netverkoop"]={state:"Uit"};
controls.hass=low;
assert.equal(get("#mode").textContent,"Automatisch");
assert.match(get("#context").textContent,/Rust · Bevestigd · 0 W · Gemeten -3\.201 W/);
assert.equal(get("#fill").style.width,"14.8%");
assert.equal(get("#minimum").style.left,"15%");
assert.equal(get("#floor").style.left,"20%");
assert.equal(get("#resumeLabel").textContent,"Hervatten 21%");
assert.equal(get("#summary")["data-peak"],"blocked");
assert.equal(controls.captions.get("Ontladen").textContent,"Minimum bereikt");
assert.equal(controls.captions.get("sell").textContent,"Netverkoop uit");
assert.equal(controls.modes.get("Ontladen").disabled,true);
await controls.choose("Ontladen");
low.states["sensor.vp_opdrachtstatus"]={state:"Onbevestigd"};
controls.hass=low;
assert.match(get("#context").textContent,/Onbevestigd/);
low.states["sensor.vp_regelstatus"]={state:"Laden",attributes:{restored:true,measured_ac_w:-1234}};
controls.hass=low;
assert.match(get("#context").textContent,/Regelstatus onbekend/);
assert.doesNotMatch(get("#context").textContent,/Gemeten/);
for (const source of ["max","fixed","surplus","solar"]) {
  controls.open("sell",{source,power_w:1000,minutes:10});
  assert.equal(get("#submit").disabled,true);
  assert.match(get("#blocked").textContent,/Netverkoop staat uit/);
  fields.override.checked=true;
  await controls.submit();
  get("#cancel").onclick();
}
assert.equal(actions.length,0);
for (const [soc,disabled] of [[null,true],[15.2,true],[15.6,false]]) {
  controls.hass=peakHass({soc_pct:soc});
  assert.equal(controls.modes.get("Ontladen").disabled,disabled);
}
// Being below the peak threshold alone does not lock manual discharge.
await controls.choose("Ontladen");
assert.deepEqual(actions.pop(),["input_select","select_option",{entity_id:"input_select.vp_mode",option:"Ontladen"}]);
controls.hass=peakHass({soc_pct:20.4,peak_allowed:true,peak_reason:"Accustand laat piekopvang toe."});
assert.equal(get("#summary")["data-peak"],"allowed");
controls.hass=peakHass({soc_pct:20.4,peak_allowed:false});
assert.equal(get("#summary")["data-peak"],"blocked");
controls.hass=peakHass({soc_pct:14.8});
controls.open("sell",forced);
assert.equal(get("#submit").disabled,true);
assert.match(get("#blocked").textContent,/Minimum bereikt/);
fields.source.value="solar";
controls.form.oninput({target:fields.source});
assert.equal(get("#submit").disabled,false);
assert.equal(get("#autoStop").hidden,false);
get("#cancel").onclick();

controls.hass=peakHass();
controls.open("sell",forced);
fields.override.checked=true;
controls.hass=low;
assert.equal(fields.override.checked,false);
controls.hass=peakHass();
await controls.submit();
assert.match(get("#notice").textContent,/risico/);
get("#cancel").onclick();
assert.equal(actions.length,0);

// A stale target or loss of control while the dialog is open must block submission.
controls.open("charge",standard[0][1]);
assert.match(get("#blocked").textContent,/hoger laaddoel/);
assert.equal(get("#submit").disabled,true);
const off=peakHass({soc_pct:14.8});
off.states["input_boolean.vp_control_enabled"]={state:"off"};
controls.hass=off;
await controls.submit();
assert.match(get("#blocked").textContent,/sturing staat uit/);
assert.equal(actions.length,0);
get("#cancel").onclick();

// A quick second tap while the service is pending must never send a second request.
let finish;
controls.hass={...peakHass(),callService:(...args)=>new Promise(resolve=>{finish=resolve;actions.push(json(args));})};
controls.choose("charge");
const pending=get("#submit").onclick();
assert.equal(get("#submit").disabled,true);
await get("#submit").onclick();
assert.equal(actions.length,1);
finish();
await pending;
assert.equal(get("dialog").open,false);
await controls.submit();
assert.equal(actions.length,1);
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",power_w:800,minutes:15}]);

// The AC quantity belongs to this request. Check feasibility without changing
// any input or storing either confirmation in the user's browser presets.
const checkEnergy=vm.runInContext("vpQuantity",world);
const duration=vm.runInContext("vpWindow",world);
const battery={...attrs,capacity_kwh:8,soc_pct:14.8};
const standardCharge={kind:"charge",source:"mixed",power_w:800,minutes:15,energy_kwh:.2};
const advice=(changes,extra={},zone="Europe/Amsterdam",limit=3200)=>
  checkEnergy({...standardCharge,...changes},{...battery,...extra},zone,limit);
assert.equal(advice({}),"");
assert.match(advice({energy_kwh:.21}),/800 W.*0,2 kWh/);
assert.match(advice({power_w:0,energy_kwh:.9}),/3\.200 W.*0,8 kWh/);
assert.equal(advice({source:"grid",energy_kwh:.7}),""); // solar can exceed the grid contribution
assert.match(advice({source:"grid",energy_kwh:1}),/0,8 kWh/);
assert.match(advice({source:"solar",energy_kwh:1}),/0,2 kWh/);
assert.match(advice({energy_kwh:100,target_pct:15.6}),/100 kWh.*0,2 kWh.*8 kWh.*0,064 kWh.*100 Wh/);
assert.equal(advice({energy_kwh:.03,target_pct:15}),""); // 15 → 15.2 on the device
assert.match(advice({energy_kwh:.05,target_pct:15}),/0,032 kWh/);
assert.equal(advice({energy_kwh:.19,target_pct:15},{capacity_kwh:null}),"");
assert.match(advice({energy_kwh:100,minutes:undefined,power_w:0},{capacity_kwh:null}),/76,8 kWh/);
assert.equal(advice({kind:"sell",source:"solar",energy_kwh:100}),""); // net PV is not battery capacity
assert.match(advice({kind:"sell",source:"fixed",energy_kwh:1},{soc_pct:65}),/0,2 kWh.*zonnestroom/);
assert.match(advice({kind:"sell",source:"surplus",energy_kwh:.1},{soc_pct:65.6,sale_floor_pct:65.1}),/0,032 kWh/);
assert.match(advice({kind:"sell",source:"max",power_w:0,energy_kwh:.1},{soc_pct:16}),/0,064 kWh/);
assert.equal(duration({end_time:"00:06"},"Europe/Amsterdam",clockNow),60000);
assert.equal(duration({end_time:"00:04"},"Europe/Amsterdam",clockNow),1439*60000);
assert.equal(duration({end_time:"00:05"},"Europe/Amsterdam",clockNow),1440*60000);
assert.equal(duration({end_time:"01:30",quarter_end:true},"Europe/Amsterdam",clockNow),10*60000);
assert.equal(duration({end_time:"01:30",minutes:7,quarter_end:true},"Europe/Amsterdam",clockNow),7*60000);
assert.equal(duration({end_time:"23:10"},"UTC",clockNow),5*60000);
assert.match(advice({end_time:"00:11"}),/0,08 kWh/);
assert.match(advice({quarter_end:true}),/0,133 kWh/);

const trialHass=(extra={},limit=3200)=>{
  const h=peakHass({...battery,...extra});
  h.states["input_number.vp_charge_limit_w"]={state:"3680"};
  h.states["input_number.vp_app_charge_limit_w"]={state:String(limit)};
  return h;
};
const tick=(field,checked=true)=>{
  fields[field].checked=checked;
  controls.form.oninput({target:fields[field]});
};
const type=(field,value)=>{
  fields[field].value=value;
  controls.form.oninput({target:fields[field]});
};
controls.hass=trialHass();
controls.choose("charge");
assert.equal(get("#quantityWarning").hidden,true);
type("target_pct","15.6");
type("energy_kwh","100");
assert.equal(get("#quantityWarning").hidden,false);
assert.equal(get("#submit").disabled,true);
assert.match(get("#quantityReason").textContent,/100 kWh.*0,064 kWh/);
assert.match(get("#blocked").textContent,/bevestig de hoeveelheid/);
await controls.submit();
assert.equal(actions.length,0);
tick("quantity_ok");
assert.equal(get("#submit").disabled,false);
// Ordinary measurement updates must not clear a valid acknowledgement or overwrite form values.
controls.hass=trialHass({soc_pct:15.2});
assert.equal(fields.quantity_ok.checked,true);
assert.equal(fields.target_pct.value,"15.6");
assert.equal(fields.energy_kwh.value,"100");
assert.match(get("#quantityReason").textContent,/0,032 kWh/);
controls.hass=trialHass({soc_pct:15.2},3000);
assert.equal(fields.quantity_ok.checked,false);
tick("quantity_ok");
type("minutes","12");
assert.equal(fields.quantity_ok.checked,false);
tick("quantity_ok");
get("#presetName").value="Test 100";
controls.savePreset();
assert.doesNotMatch([...choices.values()].join(""),/quantity_ok|override|action/);
get("#cancel").onclick();
get("#presets").children[0].children[0].onclick();
assert.equal(fields.quantity_ok.checked,false);
assert.equal(get("#submit").disabled,true);
tick("quantity_ok");
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
  power_w:800,minutes:12,target_pct:15.6,energy_kwh:100}]);
controls.choose("charge");
type("energy_kwh","100");
type("energy_kwh","0.1");
assert.equal(get("#quantityWarning").hidden,true);
assert.equal(get("#submit").disabled,false);
fields.energy_kwh.value="1"; // e.g. an autofill without input event
await controls.submit();
assert.equal(actions.length,0);
assert.equal(get("#submit").disabled,true);
get("#cancel").onclick();
controls.hass=trialHass({soc_pct:60});
controls.open("sell",{...forced,energy_kwh:1});
assert.equal(get("#quantityWarning").hidden,false);
tick("quantity_ok");
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/financiële risico/);
tick("override");
assert.equal(fields.quantity_ok.checked,true);
type("minutes","10");
assert.equal(fields.override.checked,false);
assert.equal(fields.quantity_ok.checked,false);
tick("override");
await controls.submit();
assert.equal(actions.length,0);
tick("quantity_ok");
assert.equal(fields.override.checked,true);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",...forced,minutes:10,
  energy_kwh:1,override:true}]);
controls.open("sell",{...forced,energy_kwh:1});
tick("quantity_ok");
tick("override");
controls.hass=low;
assert.equal(fields.quantity_ok.checked,false);
assert.equal(fields.override.checked,false);
assert.equal(get("#submit").disabled,true);
get("#cancel").onclick();

// Keep the current request's progress separate from a continuous charge/sale session.
const group={session_started_ts:clockNow/1000-180,session_count:4,session_kwh:.07041,session_eur:.01344};
const current={...job,...group,...standardCharge,progress_kwh:.03947,amount_eur:.0075};
controls.hass=trialHass(current);
assert.equal(get("#energy").textContent,"0,039 kWh");
assert.match(get("#session").textContent,/Hele sessie vanaf 00:02.*4 opdrachten.*0,07 kWh.*0,013/);
assert.equal(get("#energyLabel").textContent,"Deze opdracht");
get("#edit").onclick();
assert.match(get("#change").textContent,/sessie telt door/);
get("#cancel").onclick();
const quiet=trialHass({...current,session_eur:null});
quiet.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · 800 W",attributes:{confirmed_w:800}};
quiet.states["sensor.vp_regelstatus"]={state:"Laden",attributes:{measured_ac_w:-16}};
controls.hass=quiet;
assert.equal(get("#pauseHint").hidden,false);
assert.match(get("#session").textContent,/bedrag onbekend/);
quiet.states["sensor.vp_opdrachtstatus"]={state:"Vrijgegeven",attributes:{confirmed_w:0}};
controls.hass=quiet;
assert.equal(get("#pauseHint").hidden,true);
controls.hass=trialHass(current);
assert.doesNotMatch(get("#session").textContent,/onbekend/);
const last={...group,kind:"charge",finished_ts:clockNow/1000,reason:"Gestopt",progress_kwh:.03947,amount_eur:.0075};
controls.hass=trialHass({last_result:last});
assert.match(get("#result").textContent,/Laatste laadopdracht.*0,039 kWh/);
assert.match(get("#session").textContent,/0,07 kWh.*0,013/);
controls.hass=trialHass({last_result:{...last,kind:"sell",amount_eur:null,session_eur:-.021}});
assert.match(get("#session").textContent,/-.*0,021/);
assert.match(get("#result").textContent,/Laatste verkoopopdracht.*bedrag onbekend/);
controls.hass=trialHass({last_result:{...last,session_count:1}});
assert.equal(get("#session").hidden,true);
assert.equal(get("#session").textContent,"");
assert.equal(actions.length,0);
