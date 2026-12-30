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
      ".graph-update":{...el(), hidden:true}, ".graph-update button":el(),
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
vm.runInContext(code.replaceAll("import.meta.url", JSON.stringify("https://ha.example.test/vitapower_setup/static/vitapower-plan-card.js?vp_rev="+testRevision)), world);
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
states["sensor.vp_bediening"]={state:"Gereed",attributes:{sale_block:"Kooksensor nog niet ingesteld."}};
card.hass={config:{time_zone:"Europe/Amsterdam"},states};
assert.match(card.$(".export").textContent,/1 mogelijk verkoopkwartier.*geblokkeerd.*Kooksensor/);
assert.ok(card.bandNodes.some(b=>b.seg.dataset.mode === "offer"));
states["sensor.vp_bediening"]={state:"Gereed",attributes:{sale_block:""}};
card.hass={config:{time_zone:"Europe/Amsterdam"},states};
assert.doesNotMatch(card.$(".export").textContent,/geblokkeerd/);
delete states["sensor.vp_bediening"];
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

// Opening the dashboard or retrying as an admin must never install a dependency.
let requested = 0;
card.state = {...card.state, user:{is_admin:true},callWS:async()=>{requested++;}};
card.isConnected = true;
card.$(".chart-retry").onclick();
await Promise.resolve();
assert.equal(requested,0);
assert.equal(card.$(".chart-retry").hidden,false);
assert.doesNotMatch(code,/marketplace\/repository|async_install_repository|\bimport\s*\(/);
card.isConnected = false;

// Changing the installed revision may offer a refresh, never cause one.
const updateRevision = vm.runInContext("graphUpdateRevision",world);
const newerRevision = "fedcba0987654321";
const updateState = {state:"gereed",attributes:{vitapower_panel:true,vitapower_graph_revision:newerRevision}};
assert.equal(updateRevision({states:{"sensor.renamed_panel":updateState}}),newerRevision);
assert.equal(updateRevision({states:{"sensor.renamed_panel":{...updateState,attributes:{...updateState.attributes,restored:true}}}}),null);
assert.equal(updateRevision({states:{"sensor.renamed_panel":{...updateState,state:"unavailable"}}}),null);
assert.equal(updateRevision({states:{"update.other":updateState}}),null);
assert.equal(updateRevision({states:{"sensor.a":updateState,"sensor.b":{...updateState,attributes:{...updateState.attributes,vitapower_graph_revision:testRevision}}}}),null);
assert.equal(updateRevision({states:{"sensor.a":{...updateState,attributes:{...updateState.attributes,vitapower_graph_revision:"bad"}}}}),null);
assert.match(code, /<div class="graph-update" hidden>[\s\S]*?<button type="button">Pagina herladen<\/button>/);
let reloads = 0;
world.window.location = {reload(){reloads++;}};
world.setTimeout = () => assert.fail("no deferred reload");
const updated = {states:{"sensor.renamed_panel":updateState}};
const currentRevision = {states:{"sensor.renamed_panel":{...updateState,
  attributes:{...updateState.attributes,vitapower_graph_revision:testRevision}}}};
const click = {isTrusted:true};
const tab = new Card();
const notice = tab.$(".graph-update"), refreshPage = tab.$(".graph-update button");
tab.isConnected = true;
tab.hass = currentRevision;
assert.equal(notice.hidden,true);
tab.hass = updated;
tab.hass = updated;
assert.equal(notice.hidden,false);
refreshPage.onclick({isTrusted:false});
tab.hass = currentRevision;
assert.equal(notice.hidden,true);
refreshPage.onclick(click);
tab.hass = updated;
tab.isConnected = false;
refreshPage.onclick(click);
assert.equal(reloads,0);
tab.isConnected = true;
refreshPage.onclick(click);
refreshPage.onclick(click);
assert.equal(reloads,1);

// Two resource URLs may load the same module. Only the registered card owns
// the notice. Neither the second module nor a later connection may reload.
function secondModule(first,revision) {
  const moduleWorld = {...world,customElements:{
    get:name=>name==="vitapower-plan-card"?first:Controls,
    define(){assert.fail("redefinition");}
  },setTimeout:()=>assert.fail("module load scheduled a reload")};
  const url = "https://ha.example.test/vitapower_setup/static/vitapower-plan-card.js?vp_rev="+revision;
  vm.runInNewContext(code.replaceAll("import.meta.url",JSON.stringify(url)),moduleWorld);
}
world.ResizeObserver = class {observe(){} disconnect(){}};
world.setTimeout = fn => { assert.equal(fn.name,"tick"); return 1; };
world.clearTimeout = () => {};
const mounted = new Card();
mounted.isConnected = true;
mounted.connectedCallback();
secondModule(class {},newerRevision); // Older registrations may not accept notices.
secondModule(Card,testRevision);
secondModule(Card,"bad");
assert.equal(mounted.$(".graph-update").hidden,true);
secondModule(Card,newerRevision);
secondModule(Card,newerRevision);
assert.equal(mounted.$(".graph-update").hidden,false);
mounted.hass = currentRevision; // Installed bytes match the first module. Ignore the stale second URL.
assert.equal(mounted.$(".graph-update").hidden,true);
mounted.disconnectedCallback();
assert.equal(vm.runInContext("connectedGraphs.size",world),0);
const later = new Card();
later.isConnected = true;
later.connectedCallback();
assert.equal(later.$(".graph-update").hidden,false);
assert.equal(reloads,1);
later.$(".graph-update button").onclick(click);
assert.equal(reloads,2);
later.disconnectedCallback();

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
  enabled:true,recovery_limit_w:800,active:false,sale_ok:false,sale_available_kwh:0,sale_price:.13,buy_price:.24,
  sale_block:"",sale_solar_block:""};
const controlHass = extra => ({user:{id:"a"},config:{time_zone:"Europe/Amsterdam"},
  callService:async(...args)=>{actions.push(json(args));},
  states:{...states,"input_text.vp_kookstatus":{state:""},"sensor.vp_bediening":{state:"gereed",attributes:{...attrs,...extra}}}});
const controls = new Controls();
controls.hass = controlHass();
// The registered panel reports the active package independently of the driver.
assert.match(markup, /<h2>Accubediening<\/h2><span id="package">/);
assert.match(markup, /<details id="technical"><summary>Technische informatie<\/summary>[\s\S]*?id="driverVersion"[\s\S]*?<\/details>/);
assert.equal(get("#package").textContent, "Pakket onbekend");
assert.equal(get("#driverVersion").textContent, "Niet beschikbaar");
{
  const show = (tag,expected,opts={}) => {
    const h=controlHass({driver:"VitaPower NL 0.6.14",vitapower_panel:true,
      package_version:tag, ...opts});
    h.states["sensor.renamed_panel"] = h.states["sensor.vp_bediening"];
    delete h.states["sensor.vp_bediening"];
    h.states["update.shop"] = {state:"on",attributes:{installed_version:"0.6.13",latest_version:"0.6.99"}};
    controls.hass = h;
    assert.equal(get("#package").textContent, "Pakket " + expected);
    assert.equal(get("#packageVersion").textContent, expected);
    assert.equal(get("#driverVersion").textContent, "VitaPower NL 0.6.14");
  };
  for (const tag of ["0.6.24","2027.1.0b1","2027.1.0","2027.10.23b105","2028.1.0"]) show(tag,tag);
  for (const tag of ["Niet gecontroleerd","unknown","2027.13.0","2027.0.0","0.6.16b0","<b>0.6.16</b>",null,16])
    show(tag,"niet bevestigd");
  get("#technical").open = true;
  show("0.6.24","0.6.24");
  assert.equal(get("#technical").open,true);
  get("#technical").open = false;
  for (const extra of [{driver:"VitaPower NL <img>"},{driver:"VitaPower NL 0.6.14",restored:true},{driver:""}]) {
    controls.hass=controlHass(extra);
    assert.equal(get("#driverVersion").textContent, "Niet beschikbaar");
  }
  controls.hass=controlHass();
  assert.equal(actions.length,0);
}
assert.deepEqual(Array.from(controls.modes.keys()),["Automatisch","charge","Ontladen","Stand-by","sell","settings","NOM"]);
assert.equal(controls.modes.get("NOM").hidden,true);
assert.equal(controls.modes.get("NOM").disabled,true);
assert.equal(controls.getCardSize(),12);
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
// Neither a cached dashboard nor the selector alone may enable NOM during
// an update. The driver and the control panel must advertise it too.
{
  const select="input_select.vp_mode", panel="sensor.vp_bediening";
  const old=["Automatisch","Laden","Ontladen","Stand-by"], options=[...old,"NOM"];
  const nomHass=(extra={},mode="Automatisch")=>{
    const h=peakHass({driver:"VitaPower NL 0.6.22",nom_supported:true,nom_block:"",...extra});
    h.states[select]={state:mode,attributes:{options}};
    return h;
  };
  const button=controls.modes.get("NOM"), hint=controls.captions.get("NOM");
  const h=nomHass();
  for (const bad of [undefined,"Automatisch,NOM",old,["NOM"],[...old,"nom"]]) {
    h.states[select]={state:"Automatisch",attributes:{options:bad}};
    controls.hass=h;
    assert.equal(button.hidden,true);
    assert.equal(button.disabled,true);
    await button.onclick();
  }
  h.states[select]={state:"Automatisch",attributes:{options:[...options,"Verkopen"]}};
  controls.hass=h;
  assert.equal(button.hidden,false);
  assert.equal(button.disabled,false);
  assert.equal(button["aria-pressed"],"false");
  assert.match(button["aria-label"],/NOM.*Nul op de meter/);
  assert.match(hint.textContent,/Laden met zonneoverschot.*ontladen voor het huis/);
  assert.equal(controls.captions.get("Ontladen").textContent,"Nul op de meter");
  assert.equal(controls.getCardSize(),14);
  // Exercise an option-only refresh and a stale click before the next render.
  h.states[select]={state:"Automatisch",attributes:{options,restored:true}};
  await button.onclick();
  controls.hass=h;
  assert.equal(button.hidden,true);
  for(const change of [
    {nom_supported:undefined},{nom_supported:"true"},{nom_supported:false},
    {nom_block:undefined},{nom_block:"P1-meting verouderd"},{soc_pct:null},{soc_pct:101},{minimum_pct:null},
    {ev_enabled:true,ev_limit_w:0},{ev_enabled:true,ev_limit_w:800},
    {active:true,kind:"charge",source:"mixed"},{active:true,kind:"sell",source:"fixed"},
  ]) {
    controls.hass=nomHass(change);
    assert.equal(button.disabled,true);
    await button.onclick();
  }
  for (const change of [
    s=>s[select].state="unavailable",
    s=>s[panel].attributes.restored=true,
    s=>s[panel].state="unknown",
    s=>s["input_boolean.vp_control_enabled"]={state:"off"},
    s=>Object.assign(s[panel].attributes,{vitapower_panel:true,package_version:"invalid"}),
  ]) {
    const off=nomHass();
    change(off.states);
    controls.hass=off;
    assert.equal(button.disabled,true);
    await button.onclick();
  }
  controls.hass=nomHass({ev_enabled:true,ev_limit_w:null});
  assert.equal(button.disabled,false);
  controls.choose("charge");
  await button.onclick();
  assert.equal(get("dialog").open,true);
  get("#cancel").onclick();
  assert.equal(actions.length,0);
  // The rounded reserve blocks discharge only. No temporary job or sale
  // action is sent, even when the user presses the button twice.
  controls.hass=nomHass({soc_pct:15.2});
  assert.equal(controls.modes.get("Ontladen").disabled,true);
  assert.equal(button.disabled,false);
  assert.match(hint.textContent,/Minimum.*zonneoverschot/);
  await Promise.all([button.onclick(),button.onclick()]);
  assert.deepEqual(actions.pop(),["input_select","select_option",{entity_id:select,option:"NOM"}]);
  assert.equal(actions.length,0);
  assert.equal(button["aria-pressed"],"false"); // wait for HA acknowledgement
  controls.hass=nomHass({status_text:"Nul op de meter"},"NOM");
  assert.equal(get("#mode").textContent,"NOM");
  assert.equal(button["aria-pressed"],"true");
  assert.equal(controls.modes.get("Ontladen")["aria-pressed"],"false");
  assert.equal(get("#peak").hidden,true);
  assert.equal(get("#live").hidden,true);
  assert.equal(get("#modeInfo").hidden,false);
  assert.match(get("#modeInfo").textContent,/zonneoverschot.*tekort.*geen netlading of verkoop.*Automatisch/);
  controls.hass=nomHass({nom_block:"Installatie niet gereed"},"NOM");
  assert.match(hint.textContent,/Gekozen/);
  assert.match(get("#modeInfo").textContent,/zonder laadplan.*veiligheidscontroles/);
  assert.equal(button.disabled,true);
  assert.equal(button["aria-pressed"],"true");
  controls.hass=nomHass({nom_block:"P1-meting verouderd"},"NOM");
  assert.match(get("#modeInfo").textContent,/P1-meting verouderd.*Automatisch/);
  assert.equal(button.disabled,true);
  await controls.modes.get("Automatisch").onclick();
  assert.deepEqual(actions.pop(),["input_select","select_option",{entity_id:select,option:"Automatisch"}]);
  controls.hass=nomHass({},"Ontladen");
  assert.match(get("#modeInfo").textContent,/alleen het tekort.*naar het net/);
  controls.hass=nomHass();
  assert.equal(get("#modeInfo").hidden,true);
  assert.equal(actions.length,0);
}
controls.hass=peakHass({ev_enabled:true,ev_limit_w:1380,ev_reason:"Laadsessie actief"});
assert.match(get("#state").textContent,/Laadsessie actief.*maximaal.*380 W/);
assert.equal(get("#shortcuts").hidden,true);
for (const key of ["charge","sell","Ontladen"]) assert.equal(controls.modes.get(key).disabled,true);
assert.equal(controls.modes.get("settings").disabled,false);
controls.hass=peakHass({ev_enabled:true,ev_limit_w:0,ev_reason:"Wacht op de laadpaal"});
assert.match(get("#state").textContent,/Wacht op de laadpaal/);
controls.hass=peakHass({ev_enabled:true,ev_limit_w:null});
assert.match(get("#state").textContent,/geen laadsessie/);
assert.equal(get("#shortcuts").hidden,false);
assert.equal(controls.modes.get("charge").disabled,false);
controls.hass=peakHass();
assert.doesNotMatch(get("#state").textContent,/Laadpaal/);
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
// The browser may be behind the actual start time until the first HA tick.
for (const offset of [0.0001,0.275,0.989,1.1,60.4]) {
  for (const minutes of [1,2,15,1440]) {
    const start = clockNow/1000 + offset;
    controls.hass=controlHass({...forced,active:true,id:"first",actual_w:0,eta_min:null,
      started_ts:start,until_ts:start+minutes*60,progress_kwh:0});
    assert.equal(get("#remaining").textContent.replaceAll(".",""),minutes+" min");
    assert.equal(get("progress").value,0);
  }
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
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"stop",command_id:"job2"}]);
controls.hass = controlHass({last_result:{kind:"sell",finished_ts:clockNow/1000,reason:"Gestopt",progress_kwh:.24,amount_eur:.01}});
assert.match(get("#result").textContent,/Gestopt.*0,24 kWh/);
const tailSale={kind:"sell",finished_ts:clockNow/1000,reason:"Externe sturing onderbroken",progress_kwh:.163,amount_eur:.051,sale_tail_kwh:.006};
for (const [status, text] of [["pending",/wordt nog gemeten/],["complete",/Inclusief circa 0,006 kWh tijdens afbouw/],
                             ["incomplete",/Afbouw niet volledig gemeten/]]) {
  controls.hass=controlHass({last_result:{...tailSale,sale_tail_status:status}});
  assert.match(get("#result").textContent,text);
  assert.match(get("#result").textContent,/Externe sturing onderbroken.*0,163 kWh/);
}
controls.hass=controlHass({last_result:{...tailSale,kind:"charge",sale_tail_status:"pending"}});
assert.doesNotMatch(get("#result").textContent,/afbouw/i);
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
low.states["sensor.vp_regelstatus"]={state:"Rust",attributes:{measured_ac_w:-3201,ac_reported_at:clockNow/1000}};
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

// A sale opportunity and permission are independent, including the first
// configuration after installation, interrupted status updates and failures.
{
  const id="input_text.vp_kookstatus";
  const reason="Kies een kooksensor of bevestig ‘Geen kooksensor gebruiken’.";
  const firstSale=(extra={})=>{
    const h=peakHass({soc_pct:100,sale_ok:true,sale_available_kwh:2.04,
      sale_floor_pct:72.34,sale_block:reason,sale_solar_block:reason,...extra});
    h.states[id]={state:"unknown"};
    h.states["input_select.vp_mode"].attributes={options:["Automatisch","Laden","Ontladen","Stand-by"]};
    return h;
  };
  const h=firstSale();
  controls.hass=h;
  controls.choose("Verkopen");
  assert.equal(get("dialog").open,true);
  assert.equal(actions.length,0);
  assert.equal(get("#cookerChoice").hidden,false);
  assert.equal(get("#submit").disabled,true);
  assert.equal(get("#blocked").textContent,reason);
  assert.match(get("#preview").textContent,/2,04 kWh/);
  await controls.submit();
  assert.equal(actions.length,0);
  const choose=get("#noCooker").onclick;
  controls.hass={...h,callService:async()=>{throw Error("Geen toestemming");}};
  await choose();
  assert.match(get("#notice").textContent,/Geen toestemming/);
  assert.equal(get("#submit").disabled,true);
  let resolve;
  controls.hass={...h,callService:(...args)=>new Promise(done=>{actions.push(json(args)); resolve=done;})};
  const sending=choose();
  assert.equal(get("#noCooker").disabled,true);
  await choose();
  await controls.submit();
  assert.deepEqual(actions.pop(),["input_text","set_value",{entity_id:id,value:""}]);
  assert.equal(actions.length,0);
  resolve();
  await sending;
  assert.equal(get("#submit").disabled,true);
  // The helper was saved. Permission still needs to arrive from the controller.
  h.states[id]={state:""};
  controls.hass=h;
  assert.equal(get("#cookerChoice").hidden,true);
  assert.equal(get("#submit").disabled,true);
  controls.hass=peakHass({soc_pct:100,sale_ok:true,sale_available_kwh:2.04,sale_floor_pct:72.34});
  assert.equal(get("#submit").disabled,false);
  assert.equal(actions.length,0);
  await controls.submit();
  assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",
    {action:"start",kind:"sell",source:"surplus",power_w:0,quarter_end:true}]);
  for(const change of [
    x=>delete x.states[id],
    x=>x.states[id]={state:"unavailable"},
    x=>x.states[id]={state:"unknown",attributes:{restored:true}},
    x=>x.states[id]={state:"binary_sensor.koken"},
    x=>x.states["input_select.vp_netverkoop"]={state:"Uit"},
    x=>x.states["input_select.vp_netverkoop"]={state:"Automatisch na koken"},
    x=>x.states["input_select.vp_mode"]={state:"Verkopen"},
    x=>x.states["binary_sensor.vp_netverkoop_vrijgegeven"]={state:"on"},
    x=>delete x.states["sensor.vp_bediening"].attributes.sale_block,
    x=>x.states["sensor.vp_bediening"].attributes.active=true,
    x=>delete x.states["sensor.vp_bediening"],
  ]) {
    controls.hass=firstSale();
    controls.choose("sell");
    const changed=firstSale();
    change(changed);
    controls.hass=changed;
    assert.equal(get("#cookerChoice").hidden,true);
    assert.equal(get("#submit").disabled,true);
    await choose();
    await controls.submit();
    get("#cancel").onclick();
    await choose();
    assert.equal(actions.length,0);
  }
  const blocked=peakHass({sale_ok:true,sale_block:"Geen actueel plan."});
  controls.hass=blocked;
  controls.choose("sell");
  assert.equal(get("#blocked").textContent,"Geen actueel plan.");
  fields.source.value="solar";
  controls.form.oninput({target:fields.source});
  assert.equal(get("#submit").disabled,false);
  blocked.states[id]={state:"binary_sensor.koken"};
  for(const [state,pattern] of [["unavailable",/niet bereikbaar/],["on",/vijf minuten/]]) {
    blocked.states["binary_sensor.koken"]={state};
    controls.hass=blocked;
    assert.equal(get("#submit").disabled,true);
    assert.match(get("#blocked").textContent,pattern);
    await choose();
    await controls.submit();
    assert.equal(actions.length,0);
  }
  controls.hass=peakHass({sale_solar_block:"Wacht vijf minuten."});
  assert.equal(get("#blocked").textContent,"Wacht vijf minuten.");
  get("#cancel").onclick();
}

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
// Legacy panels publish no maximum. Preserve their ordinary commands and
// give near-target advice without silently rounding an entered value.
assert.match(markup,/name="target_pct"[^>]*aria-describedby="targetHint"/);
assert.match(markup,/id="targetHint"[^>]*role="status"[^>]*aria-atomic="true"/);
const targetHint = get("#targetHint");
controls.hass=trialHass();
controls.choose("charge");
assert.equal(targetHint.hidden,true);
assert.equal(targetHint.textContent,"");
assert.match(get("#submit")["aria-describedby"],/targetHint/);
for (const [goal,near] of [["15.2",true],["15.6",false],["80",false]]) {
  type("target_pct",goal);
  assert.equal(targetHint.hidden,false);
  assert.equal(targetHint["data-near"],String(near));
  assert.match(targetHint.textContent,/0,4 procentpunt/);
  if (near) assert.match(targetHint.textContent,/al stoppen of niet beginnen/);
  else assert.match(targetHint.textContent,/eerder stoppen/);
  assert.equal(get("#submit").disabled,false);
  assert.equal(get("#quantityWarning").hidden,true);
  assert.equal(fields.target_pct.value,goal);
  assert.equal(controls.request().target_pct,Number(goal));
}
type("target_pct","15.6");
controls.hass=trialHass({soc_pct:15.2});
assert.equal(targetHint["data-near"],"true");
assert.match(targetHint.textContent,/niet beginnen/);
assert.equal(fields.target_pct.value,"15.6");
controls.hass=trialHass({soc_pct:15.6});
assert.equal(targetHint.hidden,true);
assert.equal(targetHint.textContent,"");
assert.equal(get("#submit").disabled,true);
controls.hass=trialHass({soc_pct:14.8});
assert.equal(targetHint["data-near"],"false");
assert.equal(fields.target_pct.value,"15.6");
for (const invalid of ["","14.8","9","100.1","15.01","14.9","15","15.3"]) {
  type("target_pct",invalid);
  assert.equal(targetHint.hidden,true);
  assert.equal(targetHint.textContent,"");
  assert.equal(get("#submit").disabled,invalid!=="");
}
type("target_pct","15");
await controls.submit();
assert.equal(actions.length,0);
get("#targetOptions").children[0].onclick();
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",
  source:"mixed",power_w:800,minutes:15,target_pct:15.2}]);
controls.open("charge",{kind:"charge",source:"grid",power_w:800,target_pct:15});
assert.match(targetHint.textContent,/15%.*15,2%.*niet beginnen/);
get("#cancel").onclick();
controls.open("sell",{...forced,target_pct:15});
assert.equal(targetHint.hidden,true);
assert.equal(targetHint.textContent,"");
assert.doesNotMatch(get("#submit")["aria-describedby"],/targetHint/);
get("#cancel").onclick();
controls.choose("settings");
assert.equal(targetHint.hidden,true);
get("#cancel").onclick();
assert.equal(actions.length,0);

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
const observation={status:"observing",confirmed_w:800,target_pct:15.6,proposed_w:250};
for(const extra of [{}, {status:"inactive"}, {confirmed_w:750}, {proposed_w:800}, {target_pct:null}]) {
  const sh=trialHass({...current,charge_shadow:{...observation,...extra}});
  sh.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · 800 W",attributes:{confirmed_w:800}};
  controls.hass=sh;
  assert.equal(get("#shadowValue").hidden,!!Object.keys(extra).length);
  if (!get("#shadowValue").hidden) assert.match(get("#shadowValue").textContent,/Schaduwproef.*15,6%.*250 W.*geen invloed/);
  else assert.equal(get("#shadowValue").textContent,"");
}
// Reproduce an older decision snapshot alongside a newly charging battery.
const clockS=clockNow/1000;
const meterW=(watts, at=clockS, more={})=>({state:String(watts),
  attributes:{unit_of_measurement:"W",source_reported_ts:at,...more}});
const decisionAC=(watts, at=clockS-4)=>({state:"Laden",attributes:{measured_ac_w:watts,ac_reported_at:at}});
// A register acknowledgement is not proof of discharge. Show the controller's
// judgement, including a deliberate recovery stop, without issuing a command.
{
  const stalled={status:"stalled",fault:true,requested_w:2580,measured_w:-15,duration_s:385,
    retries:0,reason:"De omvormer heeft de opdracht bevestigd maar levert geen vermogen."};
  const monitor=(change={},mode="Automatisch",actual="Ontladen",confirmed=-2580,extra={})=>{
    const h=peakHass({soc_pct:20.4,peak_allowed:true,peak_reason:"Accustand laat piekopvang toe.",
      discharge_watch:{...stalled,...change},...extra});
    h.states["input_select.vp_mode"]={state:mode};
    h.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · "+confirmed+" W",attributes:{confirmed_w:confirmed}};
    h.states["sensor.vp_regelstatus"]={...decisionAC(-15),state:actual};
    h.states["sensor.vp_battery_power"]=meterW(-15);
    return h;
  };
  const cleared=()=>{
    assert.equal(get("#dischargeNotice").hidden,true);
    for (const id of ["Title","Reading","Reason"]) assert.equal(get("#discharge"+id).textContent,"");
  };
  for (const mode of ["Automatisch","Ontladen","NOM","Verkopen"]) {
    controls.hass=monitor({},mode,mode==="Verkopen"?"Verkopen":"Ontladen",-2580,mode==="Verkopen"?job:{});
    assert.equal(get("#dischargeNotice").hidden,false);
    assert.equal(get("#dischargeTitle").textContent,"Ontlading blijft uit");
    assert.equal(get("#dischargeReading").textContent,"Ontlaadverzoek 2.580 W · Gemeten AC -15 W · 6 min");
    assert.equal(get("#dischargeReason").textContent,stalled.reason);
    if (mode!=="Verkopen") assert.match(get("#context").textContent,/Ontladen gevraagd · Bevestigd/);
  }
  controls.hass=monitor({status:"retry_wait",duration_s:26},"Automatisch","Rust",0);
  assert.match(get("#dischargeTitle").textContent,/Wachten/);
  assert.match(get("#dischargeReading").textContent,/26 s/);
  controls.hass=monitor({status:"retry",fault:false,requested_w:620,retries:1,reason:""},
    "Automatisch","Ontladen",-620);
  assert.match(get("#dischargeTitle").textContent,/poging bezig/);
  assert.match(get("#dischargeReading").textContent,/620 W/);
  assert.equal(get("#dischargeReason").textContent,"");
  controls.hass=monitor({status:"blocked",requested_w:0,measured_w:null,reason:"Controleer de omvormer."},
    "Automatisch","Rust",0);
  assert.match(get("#dischargeTitle").textContent,/geblokkeerd/);
  assert.match(get("#dischargeReading").textContent,/AC-meting ontbreekt/);
  assert.doesNotMatch(get("#dischargeReading").textContent,/0 W/);
  // The final step above the target is a hold, not a successful discharge.
  const nearFloor={status:"near_floor",fault:true,target_pct:15.2,soc_pct:15.6,requested_w:610,measured_w:-15};
  controls.hass=monitor(nearFloor,"Automatisch","Rust",0,{soc_pct:15.6});
  assert.equal(get("#dischargeNotice").hidden,false);
  assert.match(get("#dischargeTitle").textContent,/Geen afgifte.*ontlaadgrens/);
  assert.match(get("#dischargeReading").textContent,/Laatste verzoek 610 W · Gemeten AC -15 W/);
  assert.equal(get("#dischargeReason").textContent,"Accu 15,6% · Doel 15,2% · Geen nieuwe poging binnen deze marge.");
  assert.match(get("#context").textContent,/Rust · Bevestigd · 0 W/);
  for (const h of [monitor(nearFloor,"Ontladen"),monitor({...nearFloor,fault:false}),monitor({status:"ok",fault:false})]) {
    controls.hass=h;
    cleared();
  }
  for (const status of ["idle","pending","ok","unknown"]) {
    controls.hass=monitor({status,duration_s:2,fault:false});
    cleared();
  }
  const disarmed=monitor();
  disarmed.states["input_boolean.vp_control_enabled"]={state:"off"};
  for (const h of [disarmed,monitor({fault:false}),monitor({},"Stand-by"),
      monitor({},"Automatisch","Rust",0),monitor({},"Laden"),monitor({},"Automatisch","Laden",800),
      monitor({},"Automatisch","Ontladen",800),monitor({status:"retry_wait"},"Verkopen"),
      monitor({},"Automatisch","Ontladen",-2580,{restored:true}),peakHass()]) {
    controls.hass=h;
    cleared();
  }
  assert.equal(actions.length,0);
}
const liveHass=extra=>{
  const h=trialHass({...current,session_eur:null,...extra});
  h.states["input_select.vp_mode"]={state:"Laden"};
  h.states["binary_sensor.vp_dispatch_confirmed"]={state:"on"};
  h.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · 800 W",attributes:{confirmed_w:800}};
  h.states["sensor.vp_regelstatus"]=decisionAC(-14);
  h.states["sensor.vp_battery_power"]=meterW(-1714);
  return h;
};
const acLine=(context,actual,paused=false)=>{
  if (context) assert.ok(get("#context").textContent.includes("Gemeten "+context),get("#context").textContent);
  else assert.doesNotMatch(get("#context").textContent,/Gemeten/);
  assert.equal(get("#actual").textContent,actual);
  assert.equal(get("#pauseHint").hidden,!paused);
  if (!paused) assert.equal(get("#pauseHint").textContent,"");
};
const chargingNow=liveHass({actual_w:1714});
controls.hass=chargingNow;
acLine("-1.714 W","1.714 W");
assert.match(get("#session").textContent,/bedrag onbekend/);
// A change to only the live meter must refresh both values. No dip has
// been observed yet. Charging and discharging have opposite polarities.
for(const [watts,actual] of [[-14,0],[-45,0],[-46,46],[530,0],[0,0],[-790,790]]) {
  chargingNow.states["sensor.vp_battery_power"]=meterW(watts);
  controls.hass=chargingNow;
  acLine(watts+" W",actual+" W");
}
// A snapshot arriving before its corresponding meter update can be newer.
chargingNow.states["sensor.vp_battery_power"]=meterW(-14,clockS-3);
chargingNow.states["sensor.vp_regelstatus"]=decisionAC(-810,clockS-1);
controls.hass=chargingNow;
acLine("-810 W","810 W");
// An unavailable source cannot be papered over with a previous reading.
for(const bad of [meterW("unavailable"),meterW("unknown"),meterW(""),meterW(-74,clockS,{restored:true}),
                  meterW(-20,clockS,{unit_of_measurement:"kW"})]) {
  chargingNow.states["sensor.vp_battery_power"]=bad;
  controls.hass=chargingNow;
  acLine(null,"—");
}
// A sale still shows net P1 export including PV. Its AC context is separate.
const sellingNow=liveHass(job);
sellingNow.states["sensor.vp_battery_power"]=meterW(650);
controls.hass=sellingNow;
acLine("650 W","1.032 W");
assert.match(get("#reading").textContent,/P1/);

const dipNow={context:"manual",started_ts:clockS-2,confirmed_w:800};
const quiet=liveHass({actual_w:0,charge_dips:{active:dipNow}});
quiet.states["sensor.vp_battery_power"]=meterW(-16);
controls.hass=quiet;
acLine("-16 W","0 W",true);
assert.match(get("#pauseHint").textContent,/vrijwel niet/);
quiet.states["sensor.vp_battery_power"]=meterW(-800);
controls.hass=quiet;
acLine("-800 W","800 W");
quiet.states["sensor.vp_battery_power"]=meterW(-16);
quiet.states["binary_sensor.vp_dispatch_confirmed"]={state:"off"};
controls.hass=quiet;
acLine("-16 W","0 W");
quiet.states["binary_sensor.vp_dispatch_confirmed"]={state:"on"};
quiet.states["sensor.vp_opdrachtstatus"]={state:"Vrijgegeven",attributes:{confirmed_w:0}};
controls.hass=quiet;
acLine("-16 W","0 W");
// Start-up and another job's rest event cannot masquerade as a new pause.
for(const active of [null,{...dipNow,started_ts:clockS-61},{...dipNow,context:"planned"},
                     {...dipNow,confirmed_w:1200},{...dipNow,started_ts:clockS+1}]) {
  const warm=liveHass({actual_w:0,charge_dips:{active}});
  warm.states["sensor.vp_battery_power"]=meterW(-16);
  controls.hass=warm;
  acLine("-16 W","0 W");
}
for (const bad of [undefined,meterW(-18,clockS-6),meterW(-18,clockS+30),meterW(-14,null)]) {
  const stale=liveHass({actual_w:0,charge_dips:{active:dipNow}});
  stale.states["sensor.vp_regelstatus"]=decisionAC(-14, clockS-15);
  stale.states["sensor.vp_battery_power"]=bad;
  controls.hass=stale;
  acLine(null,"—");
}
// A time-stamped fallback can display AC during a delivery delay but cannot
// confirm a physical interruption without a valid meter.
const fallback=liveHass({actual_w:0,charge_dips:{active:dipNow}});
delete fallback.states["sensor.vp_battery_power"];
fallback.states["sensor.vp_regelstatus"]=decisionAC(-16,clockS-1);
controls.hass=fallback;
acLine("-16 W","0 W");
fallback.states["sensor.vp_battery_power"]=meterW("-0.0");
controls.hass=fallback;
acLine("0 W","0 W",true);
const justStarted=liveHass({actual_w:0,started_ts:clockS-.1});
justStarted.states["sensor.vp_battery_power"]=meterW(-15,clockS-1);
controls.hass=justStarted;
acLine(null,"—");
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

// The one displayed and editable target is the user's own goal.
assert.equal(fields.stop_pct,undefined);
assert.equal(fields.separate_limit,undefined);
const separateGoals = {active:true,kind:"charge",source:"mixed",power_w:1720,minutes:3,
  started_ts:clockS-30,until_ts:clockS+150,id:"separate",soc_pct:15.2,
  stop_pct:15.6,target_pct:16,progress_kwh:.014,amount_eur:.004};
const observedTrial = (limit,extra={})=>{
  const h=trialHass({...separateGoals,...extra,charge_shadow:{...observation,confirmed_w:1720,
    target_pct:limit,proposed_w:500}});
  h.states["input_select.vp_mode"]={state:"Laden"};
  h.states["sensor.vp_opdrachtstatus"]={state:"Bevestigd · 1.720 W",attributes:{confirmed_w:1720}};
  return h;
};
controls.hass=observedTrial(16);
assert.equal(get("#title").textContent,"Laden");
assert.match(get("#goal").textContent,/1\.720 W.*tot 15,6%/);
assert.doesNotMatch(get("#goal").textContent,/tot 16%/);
assert.match(get("#shadowValue").textContent,/Schaduwberekening.*500 W.*geen invloed/);
assert.doesNotMatch(get("#shadowValue").textContent,/16%/);
controls.hass=observedTrial(15.6);
assert.equal(get("#shadowValue").hidden,true);
assert.equal(get("#shadowValue").textContent,"");
controls.hass=observedTrial(16);
get("#edit").onclick();
assert.equal(get("#change").hidden,false);
assert.doesNotMatch(get("#change").textContent,/omvormergrens|laadproef/);
assert.equal(Number(fields.target_pct.value),15.6);
assert.match(get("#targetHint").textContent,/niet beginnen/);
assert.equal(get("#submit").textContent,"Opdracht vervangen");
const replacement={kind:"charge",source:"mixed",power_w:1720,minutes:3,target_pct:15.6};
assert.deepEqual(json(controls.request()),replacement);
get("#presetName").value="Gewoon laden";
controls.savePreset();
assert.deepEqual(json(controls.personal[0]),["Gewoon laden",replacement]);
assert.equal(actions.length,0);
get("#cancel").onclick();
controls.choose("charge");
assert.equal(Number(fields.target_pct.value),15.6);
get("#cancel").onclick();
// A separately chosen preset retains the requested goal.
controls.open("charge",standard[1][1]);
assert.equal(Number(fields.target_pct.value),100);
assert.doesNotMatch(get("#change").textContent,/omvormergrens/);
get("#cancel").onclick();
get("#edit").onclick();
controls.hass=observedTrial(16,{soc_pct:15.6});
assert.equal(get("#submit").disabled,true);
assert.equal(Number(fields.target_pct.value),15.6);
await controls.submit();
assert.equal(actions.length,0);
get("#cancel").onclick();
controls.hass=observedTrial(16);
get("#edit").onclick();
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",...replacement,command_id:"separate"}]);
controls.hass=trialHass({...separateGoals,stop_pct:undefined});
assert.equal(get("#title").textContent,"Laden");
assert.match(get("#goal").textContent,/tot 16%/);
assert.doesNotMatch(get("#goal").textContent,/Stopdoel|Bovengrens/);
get("#edit").onclick();
assert.equal(Number(fields.target_pct.value),16);
assert.doesNotMatch(get("#change").textContent,/omvormergrens/);
assert.doesNotMatch(get("#submit")["aria-describedby"],/change/);
get("#cancel").onclick();
// The result can change once the battery settles, without a new stop.
const provisional={...last,reason:"Stopdoel gezien"};
controls.hass=trialHass({last_result:provisional});
assert.match(get("#result").textContent,/Stopdoel gezien/);
controls.hass=trialHass({last_result:{...provisional,verdict:"Na stabilisatie 15,6%"}});
assert.match(get("#result").textContent,/Na stabilisatie 15,6%.*0,039 kWh/);
assert.doesNotMatch(get("#result").textContent,/Stopdoel gezien/);
controls.hass=trialHass({last_result:{...provisional,verdict:""}});
assert.match(get("#result").textContent,/Stopdoel gezien/);
assert.equal(actions.length,0);

// Every tenth between 10 and 100, including the last ordinary device
// step. Extra headroom is never used at the expense of a hard limit.
const limitChoice=vm.runInContext("vpLimitChoice",world);
for (const maximum_pct of [15.2,15.9,60,99.6,100]) {
  for(let n=100;n<=1000;n++){
    const raw=n/10, result=limitChoice(String(raw),{soc_pct:9.6,maximum_pct});
    if (n%4===0 && raw<=maximum_pct) {
      const next=(n+4)/10;
      assert.deepEqual(json(result),next<=maximum_pct ? {stop:raw,limit:next} : {stop:raw});
    } else {
      assert.ok(result.error);
      assert.equal(result.stop,undefined);
      assert.ok(result.choices.every(x=>x>=10 && x<=maximum_pct && x===Math.round(x*2.5)/2.5));
    }
  }
}
for (const maximum_pct of [undefined,null,"100",0,true,Infinity,NaN,100.1,15.6,15.9]) {
  controls.hass=trialHass({maximum_pct});
  controls.choose("charge");
  type("target_pct","15.6");
  assert.equal(get("#submit").disabled,false);
  assert.doesNotMatch(get("#autoStop").textContent,/extra meetstap/);
  await controls.submit();
  assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
    power_w:800,minutes:15,target_pct:15.6}]);
}
controls.hass=trialHass({maximum_pct:100});
controls.choose("charge");
type("target_pct","15");
assert.equal(fields.target_pct.value,"15");
assert.equal(get("#submit").disabled,true);
assert.match(get("#blocked").textContent,/stappen van 0,4/);
assert.deepEqual(get("#targetOptions").children.map(b=>b.textContent),["Kies 15,2%"]);
await controls.submit();
assert.equal(actions.length,0);
type("target_pct","15.4");
assert.deepEqual(get("#targetOptions").children.map(b=>b.textContent),["Kies 15,2%","Kies 15,6%"]);
get("#targetOptions").children[1].onclick();
assert.equal(fields.target_pct.value,"15.6");
assert.equal(get("#targetOptions").hidden,true);
assert.equal(get("#submit").disabled,false);
assert.match(get("#autoStop").textContent,/Stopt vanzelf bij 15,6%.*extra meetstap.*0,4 procentpunt hoger/);
assert.doesNotMatch(get("#autoStop").textContent,/16%/);
assert.equal(actions.length,0);
// Never substitute a different target as limits and SOC change.
for (const change of [{maximum_pct:15.5},{maximum_pct:100,soc_pct:15.6}]) {
  controls.hass=trialHass(change);
  assert.equal(get("#submit").disabled,true);
  assert.equal(fields.target_pct.value,"15.6");
  await controls.submit();
  assert.equal(actions.length,0);
}
controls.hass=trialHass({maximum_pct:15.9});
assert.equal(get("#submit").disabled,false);
assert.doesNotMatch(get("#autoStop").textContent,/extra meetstap/);
controls.hass=trialHass({maximum_pct:16});
assert.match(get("#autoStop").textContent,/extra meetstap/);
get("#presetName").value="Doel 15,6";
controls.savePreset();
assert.deepEqual(json(controls.personal[0]),["Doel 15,6",
  {kind:"charge",source:"mixed",power_w:800,minutes:15,target_pct:15.6}]);
assert.doesNotMatch([...choices.values()].join(""),/stop_pct|command_id|separate_limit/);
assert.equal(actions.length,0);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
  power_w:800,minutes:15,stop_pct:15.6,target_pct:16}]);
controls.hass=trialHass({maximum_pct:15.6});
get("#presets").children[0].children[0].onclick();
assert.equal(Number(fields.target_pct.value),15.6);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
  power_w:800,minutes:15,target_pct:15.6}]);

// A legacy 15% shortcut shows its usable step up front. Editing the
// offered step by hand clears that note and never silently re-rounds.
controls.hass=trialHass({maximum_pct:100});
controls.open("charge",standard[0][1]);
assert.equal(Number(fields.target_pct.value),15.2);
assert.match(get("#targetHint").textContent,/15%.*15,2%/);
assert.match(get("#autoStop").textContent,/Stopt vanzelf bij 15,2%/);
type("target_pct","15");
assert.equal(get("#targetHint").textContent,"");
assert.equal(get("#submit").disabled,true);
get("#cancel").onclick();
controls.open("charge",standard[0][1]);
assert.equal(actions.length,0);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",source:"mixed",
  power_w:800,stop_pct:15.2,target_pct:15.6}]);

// The source, power, duration and kWh stop still apply. Capacity calculations
// must use the user's lower goal, never the inverter ceiling.
for (const source of ["solar","mixed","grid"]) {
  controls.hass=trialHass({maximum_pct:100});
  controls.open("charge",{source,power_w:760,minutes:30,energy_kwh:.05,target_pct:15.2,
    end_time:"02:30",quarter_end:true});
  assert.match(get("#quantityReason").textContent,/0,032 kWh/);
  await controls.submit();
  assert.equal(actions.length,0);
  tick("quantity_ok");
  assert.match(get("#autoStop").textContent,/Stopt vanzelf bij 15,2%/);
  await controls.submit();
  assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",
    source,power_w:760,minutes:30,energy_kwh:.05,stop_pct:15.2,target_pct:15.6,end_time:"02:30",quarter_end:true}]);
}
for (const limits of [{minutes:5},{energy_kwh:.05},{target_pct:100},{target_pct:99.6},{target_pct:60}]) {
  controls.hass=trialHass({maximum_pct:100});
  controls.open("charge",{source:"mixed",power_w:800,...limits});
  const expected=limits.target_pct<100 ? {stop_pct:limits.target_pct,target_pct:limits.target_pct+.4} : limits;
  assert.match(get("#autoStop").textContent,/Stopt vanzelf/);
  if (expected.stop_pct) assert.match(get("#autoStop").textContent,/extra meetstap/);
  else assert.doesNotMatch(get("#autoStop").textContent,/extra meetstap/);
  assert.equal(actions.length,0);
  await controls.submit();
  assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",kind:"charge",
    source:"mixed",power_w:800,...expected}]);
}
// Autofill without a DOM event must never submit an unseen extra step.
controls.hass=trialHass({maximum_pct:100});
controls.choose("charge");
fields.target_pct.value="16";
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/Controleer je laaddoel/);
assert.match(get("#autoStop").textContent,/Stopt vanzelf bij 16%/);
get("#cancel").onclick();
for (const kind of ["settings","sell"]) {
  controls.choose(kind);
  assert.equal(get("#targetOptions").hidden,true);
  assert.doesNotMatch(get("#autoStop").textContent,/extra meetstap/);
  get("#cancel").onclick();
}
// Recompute the hardware step from the lower goal on edit, with the
// original command id. Block a stale edit if a new job has taken over.
controls.hass=observedTrial(16,{maximum_pct:100});
get("#edit").onclick();
assert.equal(Number(fields.target_pct.value),15.6);
await controls.submit();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"start",...replacement,stop_pct:15.6,
  target_pct:16,command_id:"separate"}]);
get("#edit").onclick();
controls.hass=observedTrial(16,{maximum_pct:100,id:"changed"});
await controls.submit();
assert.equal(actions.length,0);
assert.match(get("#notice").textContent,/gewijzigd/);
get("#cancel").onclick();
await controls.choose("Automatisch");
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"stop",command_id:"changed"}]);
controls.hass=controlHass({...job,id:undefined});
await get("#stop").onclick();
assert.deepEqual(actions.pop(),["vitapower_setup","opdracht",{action:"stop"}]);
assert.equal(actions.length,0);
