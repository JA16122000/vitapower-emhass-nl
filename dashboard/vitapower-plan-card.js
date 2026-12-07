// Local Home Assistant Lovelace card. All measurements and schedules stay in the browser.
const QUARTER = 15 * 60 * 1000;
const DAY = 24 * 60 * 60 * 1000;
const EURO = new Intl.NumberFormat("nl-NL", {
  minimumFractionDigits: 3, maximumFractionDigits: 4,
});
const WATTS = new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 });
const GRAPH_REVISION = new URL(import.meta.url).searchParams.get("vp_rev") || "unversioned";
let graphReloadTimer, graphReloadTarget;

function graphUpdateRevision(hass) {
  const revisions = new Set(Object.entries(hass.states || {}).filter(([id, state]) =>
    id.startsWith("update.") && !["unknown","unavailable"].includes(state.state) &&
    !state.attributes?.restored && state.attributes?.in_progress === false && !state.attributes?.update_stage &&
    /^[a-f0-9]{16}$/.test(state.attributes?.vitapower_graph_revision || "")
  ).map(([,state]) => state.attributes.vitapower_graph_revision));
  return revisions.size === 1 ? [...revisions][0] : null;
}

function graphEditing() {
  if (window.location.pathname.startsWith("/config/") || /[?&]edit=1(?:&|$)/.test(window.location.search || "")) return true;
  let focused = document.activeElement;
  while (focused?.shadowRoot?.activeElement) focused = focused.shadowRoot.activeElement;
  if (focused?.isContentEditable || focused?.matches?.("textarea,input:not([type=range]):not([type=checkbox]):not([type=radio]):not([type=button])")) return true;
  const pending = [document];
  while (pending.length) {
    for (const element of pending.pop().querySelectorAll("*")) {
      if (element.localName === "hui-root" && element.lovelace?.editMode) return true;
      if (["ha-dialog","ha-adaptive-dialog","wa-dialog","dialog"].includes(element.localName) && element.open) return true;
      if (["hui-editor","hui-dialog-raw-config-editor"].includes(element.localName)) return true;
      if (element.shadowRoot) pending.push(element.shadowRoot);
    }
  }
  return false;
}

function requestGraphReload(revision) {
  if (!/^[a-f0-9]{16}$/.test(revision || "")) return;
  graphReloadTarget = revision;
  if (graphReloadTimer) return;
  const attempt = () => {
    graphReloadTimer = null;
    if (graphEditing()) { graphReloadTimer = setTimeout(attempt,15_000); return; }
    try {
      // One reload per revision, including when two old resource URLs race.
      const key = "vitapower.graph.reload";
      if (window.sessionStorage.getItem(key) === graphReloadTarget) return;
      window.sessionStorage.setItem(key,graphReloadTarget);
    } catch { return; } // Storage denial must never create a reload loop.
    window.location.reload();
  };
  graphReloadTimer = setTimeout(attempt,0);
}

function createClock(zone) {
  const date = new Intl.DateTimeFormat("sv-SE", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
  });
  const time = new Intl.DateTimeFormat("nl-NL", {
    timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  // A local day can contain 92, 96 or 100 quarters. Don't subtract 24 h from local midnight.
  function quarters(key) {
    const nominal = Date.parse(key + "T00:00:00Z");
    const starts = [];
    for (let t = nominal - DAY; t < nominal + 2 * DAY; t += QUARTER) {
      if (date.format(t) === key) starts.push(t);
    }
    return starts;
  }
  return { date, time, quarters };
}

function slotsOf(entity, valueKey) {
  const result = new Map();
  const slots = entity?.attributes?.slots;
  if (!Array.isArray(slots)) return result;
  for (const slot of slots) {
    if (!slot || typeof slot[valueKey] !== "number" || !Number.isFinite(slot[valueKey])) continue;
    const start = Date.parse(slot.start);
    const end = Date.parse(slot.end);
    if (Number.isFinite(start) && start % QUARTER === 0 && end - start === QUARTER) {
      result.set(start, slot);
    }
  }
  return result;
}

function planForQuarter(plan, prices, provider, session, now) {
  const a = plan?.attributes;
  if (plan?.state !== "ready" || a?.valid !== true || a.restored ||
      prices?.attributes?.status !== "ok" || prices.attributes.restored ||
      !provider || a.price_source !== provider || prices.attributes.source !== provider ||
      !session || session.attributes?.restored || a.session_id !== session.state) return false;
  const boot = Date.parse(session.state);
  const solved = Date.parse(a.solve_started_at);
  const generated = Date.parse(a.generated_at);
  const priceUpdate = Date.parse(prices.last_updated);
  const quarter = Math.floor(now / QUARTER) * QUARTER;
  const until = Date.parse(a.valid_until);
  const window = (quarter <= solved && solved <= generated && generated < until && until === quarter + QUARTER && now < until) ||
    (until === quarter && quarter - 90000 <= solved && solved <= generated && generated < quarter && now < quarter + 60000);
  return window && boot <= solved && solved <= generated && generated <= now &&
    priceUpdate <= solved && Date.parse(a.prices_updated_at) === priceUpdate;
}

function saleOpportunity(slot, startSoc) {
  const offer = slot?.sale;
  if (!slot?.lookahead || !Number.isFinite(slot.power_w) || slot.power_w > 0 ||
      !Number.isFinite(offer?.floor_pct) || offer.floor_pct < 0 || offer.floor_pct >= 100 ||
      !Number.isFinite(offer.ac_wh_per_pct) || offer.ac_wh_per_pct <= 0 ||
      !Number.isFinite(startSoc) || startSoc < 0 || startSoc > 100) return false;
  return (startSoc - offer.floor_pct) * offer.ac_wh_per_pct * 4 >= 10;
}


const CHART_TAG = "statistics-graph-chart-card";
const CHART_REPOSITORY_ID = "1034932856";
const CHART_REPOSITORY = "cataseven/Statistics-Graph-Chart-Card";
const CHART_PATH = "/local/community/Statistics-Graph-Chart-Card/statistics-graph-chart-card.js";
const CHART_HACS_PATH = "/hacsfiles/Statistics-Graph-Chart-Card/statistics-graph-chart-card.js";
let chartLoading;

function chartResource(resources) {
  return (Array.isArray(resources) ? resources : []).find(resource => {
    try {
      const url = new URL(resource.url, location.origin);
      return url.origin === location.origin && [CHART_PATH, CHART_HACS_PATH].includes(url.pathname);
    } catch { return false; }
  });
}

// The confirmed wizard provisions the card. Reuse Marketplace's exact versioned URL.
async function loadChartResource(hass) {
  if (customElements.get(CHART_TAG)) return;
  let resources;
  try { resources = await hass.callWS({type:"lovelace/resources"}); } catch { resources = []; }
  const existing = chartResource(resources);
  if (customElements.get(CHART_TAG)) return;
  if (existing) { await import(existing.url); return; }
  if (!hass.user?.is_admin) { await import(CHART_PATH); return; }
  const info = await hass.callWS({type:"marketplace/repository/info", repository_id:CHART_REPOSITORY_ID});
  if (info.full_name?.toLowerCase() !== CHART_REPOSITORY.toLowerCase()) throw Error("Statistics Graph ontbreekt in de catalogus");
  if (!info.installed) {
    await hass.callWS({type:"marketplace/repository/install", repository:CHART_REPOSITORY_ID});
    try { resources = await hass.callWS({type:"lovelace/resources"}); } catch { resources = []; }
    const saved = chartResource(resources);
    if (saved) { await import(saved.url); return; }
  }
  if (!customElements.get(CHART_TAG)) await import(CHART_PATH);
}

function ensureChart(hass) {
  if (!chartLoading) chartLoading = loadChartResource(hass).finally(() => { chartLoading = null; });
  return chartLoading;
}

const PRICE_BANDS = [[0.20,"#36cf83"],[0.27,"#9ad65b"],[0.34,"#f2d35c"],
  [0.41,"#f49a4e"],[0.48,"#ec5b64"]];
const PLAN_COLORS = {idle:"#82919b", charge:"#36cf83", discharge:"#f4cf48", offer:"#ad88d8", sale:"#b45fff"};
// Attribute readers may drop raw nulls. A numeric placeholder transformed to null
// preserves every missing quarter as a visible gap, without ever showing 0 EUR.
const GAP = -Number.MAX_VALUE;
const GAP_TRANSFORM = "return x === " + GAP + " ? null : x";
const socOK = value => Number.isFinite(value) && value >= 0 && value <= 100;

function priceColor(value) {
  if (!Number.isFinite(value)) return "var(--primary-text-color)";
  const index = PRICE_BANDS.findIndex(([limit]) => value < limit);
  if (index === 0) return PRICE_BANDS[0][1];
  if (index < 0) return PRICE_BANDS.at(-1)[1];
  const [lo, a] = PRICE_BANDS[index-1], [hi, b] = PRICE_BANDS[index];
  const fraction = (value-lo)/(hi-lo);
  const rgb = [1,3,5].map(k => Math.round(parseInt(a.slice(k,k+2),16)*(1-fraction)+parseInt(b.slice(k,k+2),16)*fraction));
  return "rgb(" + rgb.join(",") + ")";
}

let rangeSequence = 0;

function statisticsConfig(prices, plan, hours, tomorrow, rangeGroup) {
  const attribute = {data_attribute:"vp_chart", data_time_field:"time", data_value_field:"value",
    value_transform:GAP_TRANSFORM, show_state:false, break_on_null:true, carry_forward_ms:0};
  return {
    type:"custom:"+CHART_TAG, card_header:"", card_padding:0, card_background_color:"transparent",
    chart_mode:"timeline", time_zone:"server", graph_start:tomorrow?"tomorrow":"day",
    date_picker_group:rangeGroup,
    hours_to_show:hours, group_by:"raw", points_per_hour:4, height:278,
    show_full_period:true, show_y_axis:true, show_y2_axis:true, show_y_axis_label:false,
    lower_bound:"~0", lower_bound_secondary:0, upper_bound_secondary:100,
    y_axis_ticks:4, y_axis_round_ticks:false, y_axis_decimals:2, y_axis_number_format:"comma",
    show_points:false, show_legend:false, show_tooltip:true, crosshair:true,
    show_tooltip_total:false, show_now_line:true, now_line_color:"#a5b7bd", now_line_style:"dashed",
    show_grid:true, x_axis_interval:hours>25?"6h":"4h", x_axis_datetime_format:"HH:mm", update_interval:30,
    entities:[
      {...attribute, entity:prices, name:"Inkoopprijs", unit:"€/kWh", decimals:4,
        line_width:2.7, smooth:true, show_fill:true, gradient:true, fill_opacity:.28, color:"threshold",
        color_thresholds:{enabled:true, direction:"horizontal", transition:"smooth",
          values:PRICE_BANDS.map(([value,color]) => ({value,color}))}},
      {entity:"sensor.vp_soc", name:"Gemeten acculading", unit:"%", decimals:1, y_axis:"secondary",
        show_state:false, show_fill:false, line_width:1.7, color:"#50b9ad", break_on_null:true,
        value_transform:"return t > now || x < 0 || x > 100 ? null : x"},
      {...attribute, entity:plan, name:"Verwachte acculading", unit:"%", decimals:1,
        y_axis:"secondary", show_fill:false, smooth:true, line_width:1.8, line_style:"dashed", color:"#93b8cc"},
    ],
  };
}

function statisticsPoints(starts, prices, plan, valid, now, liveSoc) {
  const price = [], soc = [];
  const point = (t, value) => ({time:new Date(t).toISOString(), value});
  for (const t of starts) {
    price.push(point(t, prices.get(t)?.price ?? GAP));
    const value = valid && plan.get(t)?.soc_end_pct;
    soc.push(point(Math.min(t+QUARTER, starts.at(-1)+QUARTER-1),
      valid && t+QUARTER>now && socOK(value) ? value : GAP));
  }
  price.push(point(starts.at(-1)+QUARTER-1, prices.get(starts.at(-1))?.price ?? GAP));
  const current = Math.floor(now/QUARTER)*QUARTER;
  if (valid && starts.includes(current) && plan.has(current) && socOK(liveSoc)) {
    // Start the forecast at the actual current charge, then the end-of-quarter estimate.
    soc.push(point(now, liveSoc));
    soc.sort((a,b) => Date.parse(a.time)-Date.parse(b.time));
  }
  return {price, soc};
}

class VitaPowerPlanCard extends HTMLElement {
  constructor() {
    super();
    this.rangeGroup = "vitapower-plan-" + (++rangeSequence);
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { display: block; padding: 16px; color: var(--primary-text-color);
          background: linear-gradient(145deg,rgba(37,99,91,.10),transparent 72%),var(--ha-card-background,var(--card-background-color));
          border-radius: var(--ha-card-border-radius,16px); }
        [hidden] { display:none!important; }
        .statistics:empty { display:none; }
        .plot { position:relative; min-width:0; }
        .statistics { --ha-card-border-width:0; --ha-card-box-shadow:none;
          --ha-card-background:transparent; --ha-card-border-color:transparent; }
        .with-statistics canvas { display:none; }
        .marker { position:absolute; pointer-events:none; border-left:1px dashed var(--primary-text-color);
          opacity:.68; z-index:1; }
        .lanes { position:relative; height:18px; overflow:hidden; }
        .lane { position:relative; height:6px; margin-bottom:3px; }
        .seg { position:absolute; height:6px; box-sizing:border-box; border-radius:0; }
        .caption { text-align:center; font-size:11px; color:var(--secondary-text-color); margin:2px 0 8px; }
        .current { margin: 12px 0 4px; font-variant-numeric: tabular-nums; }
        .current strong { font-size: 1.65rem; margin-inline-end: 5px; }
        .current span { font-size:13px; color:var(--secondary-text-color); }
        .export { margin: 6px 0; color: var(--secondary-text-color); font-size: .88rem; }
        header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .65rem; }
        h2 { margin: 0; font: 500 1.22rem var(--paper-font-body1_-_font-family, sans-serif); }
        .days { display: flex; gap: 3px; }
        button { background: transparent; color: inherit; border: 1px solid var(--divider-color, #8892);
          border-radius: 18px; min-height: 32px; padding: 4px 10px; cursor: pointer; font: inherit; }
        button[aria-pressed=true] { background: var(--primary-color, #0788c0); color: var(--text-primary-color, white); }
        canvas { width: 100%; height: 225px; display: block; cursor: crosshair; touch-action: pan-y; }
        .meta, .detail, .legend { font-size: .89rem; line-height: 1.45; }
        .meta { color: var(--secondary-text-color); margin: 9px 0 0; }
        .legend { display: flex; flex-wrap: wrap; gap: 4px 1.1rem; margin-bottom: 2px; }
        .legend span { display: inline-flex; align-items: center; gap: 5px; }
        i { border-radius: 2px; width: 13px; height: 7px; }
        .charge { background: #31ae69; } .discharge { background: #f1b62f; }
        .price { background: linear-gradient(90deg,#43a878,#e4aa39,#d95453); height: 3px; }
        .idle { background: #82919b; } .offer { border: 1px dashed #aa83cd; height: 4px; }
        .sale { background: #ac65dc; }
        .soc-line { height: 0; border-top: 2px dashed #93b8cc; }
        .detail { margin: 4px 0 0; min-height: 2.5em; font-variant-numeric: tabular-nums; }
        input { width: 100%; margin: 4px 0; accent-color: var(--primary-color); }
      </style>
      <ha-card>
        <header>
          <h2>Stroomprijs en accuplanning</h2>
      <div class="days"><button type="button" aria-pressed="true">Samen</button>
          <button type="button" aria-pressed="false">Vandaag</button>
          <button type="button" aria-pressed="false">Morgen</button></div>
        </header>
        <p class="current"><strong></strong><span></span></p>
        <p class="meta"></p>
        <div class="plot"><div class="statistics"></div><div class="marker" hidden></div></div>
        <div class="lanes" hidden><div class="lane"></div><div class="lane"></div></div>
        <p class="caption"></p>
        <canvas role="img" aria-label="Kwartierprijzen, huishoudplan en apart de verkoopkansen"></canvas>
        <div class="legend">
          <span><i class="price"></i>Inkoopprijs</span><span><i class="charge"></i>Laden</span>
          <span><i class="discharge"></i>Ontladen</span><span><i class="idle"></i>Rust</span>
          <span><i class="offer"></i>Verkoopkans</span><span><i class="sale"></i>Verkopen (vrijgegeven)</span>
          <span><i style="background:#50b9ad;height:3px"></i>Gemeten acculading</span>
          <span><i class="soc-line"></i>Verwachte acculading</span>
        </div>
        <p class="full"></p><p class="export"></p>
        <button class="chart-retry" type="button" hidden>Grafiek opnieuw laden</button>
        <input type="range" min="0" step="1" aria-label="Kies een kwartier">
        <p class="detail" aria-live="polite"></p>
      </ha-card>`;
    this.$ = (selector) => this.shadowRoot.querySelector(selector);
    this.$(".chart-retry").onclick = () => { this.triedChart = false; this.render(); };
    this.dayMode = 0;
    this.selected = null;
    this.zone = "";
    this.dayKey = "";
    this.now = Date.now();
    this.shadowRoot.querySelectorAll(".days button").forEach((button, index) => {
      button.onclick = () => {
        this.dayMode = index;
        this.selected = null;
        this.render();
      };
    });
    this.$("canvas").onclick = (event) => {
      if (!this.geometry) return;
      const { left, width } = this.geometry;
      const fraction = (event.clientX - this.$("canvas").getBoundingClientRect().left - left) / width;
      this.select(Math.floor(fraction * this.starts.length));
    };
    this.$("input").oninput = (event) => this.select(Number(event.target.value));
    const inspect = event => {
      if (!this.axis || !this.starts?.length) return;
      const x = event.clientX-this.$(".plot").getBoundingClientRect().left;
      const a = this.axis;
      if (x<a.x0 || x>a.x1) return;
      const index = Math.floor((a.t0+(x-a.x0)/a.scale-this.starts[0])/QUARTER);
      if (index<0 || index>=this.starts.length) return;
      if (event.type === "pointerdown") this.select(index);
      else if (event.pointerType !== "touch" && this.hover !== index) { this.hover=index; this.render(); }
    };
    // The child chart handles pointer events; observe them before it stops bubbling.
    this.$(".plot").addEventListener("pointermove", inspect, {capture:true,passive:true});
    this.$(".plot").addEventListener("pointerdown", inspect, {capture:true,passive:true});
    this.$(".plot").addEventListener("pointerleave", () => { this.hover=null; this.render(); });
  }

  setConfig(config) {
    this.config = { prices: "sensor.vp_prices", plan: "sensor.vp_plan", ...config };
    if (this.state) this.hass = this.state;
  }

  getCardSize() { return 8; }

  connectedCallback() {
    this.chartRangePending = true;
    this.chartDataKey = null;
    this.resize = new ResizeObserver(() => this.render());
    this.resize.observe(this);
    // Marketplace resources may register after this card. The next render upgrades in place.
    const tick = () => {
      this.render();
      this.timer = setTimeout(tick, 30_000 - Date.now() % 30_000 + 30);
    };
    this.timer = setTimeout(tick, 30_000 - Date.now() % 30_000 + 30);
    this.render();
  }

  disconnectedCallback() {
    this.resize?.disconnect();
    clearTimeout(this.timer);
    this.chartObserver?.disconnect();
    cancelAnimationFrame(this.positionFrame);
  }

  set hass(hass) {
    this.state = hass;
    const installed = graphUpdateRevision(hass);
    if (this.isConnected && installed && installed !== GRAPH_REVISION) requestGraphReload(installed);
    if (!this.config) return;
    const zone = hass.config?.time_zone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    const prices = hass.states[this.config.prices];
    const plan = hass.states[this.config.plan];
    const provider = hass.states["input_select.vp_price_source"]?.state;
    const session = hass.states["input_text.vp_plan_session"];
    const status = ["input_select.vp_netverkoop","input_select.vp_strategy","input_boolean.vp_control_enabled",
      "binary_sensor.vp_netverkoop_vrijgegeven","sensor.vp_soc"].map(id => hass.states[id]?.state || "");
    const extra = status.join("|");
    if (this.zone === zone && this.priceEntity === prices && this.planEntity === plan &&
        this.provider === provider && this.session === session && this.extra === extra) return;
    this.revision = (this.revision || 0) + 1;
    this.extra = extra;
    this.policy = status[0];
    this.lookahead = status[1] === "Vooruit plannen";
    this.armed = status[2] === "on";
    this.granted = status[3] === "on" && this.armed && ["Alleen met knop","Automatisch na koken"].includes(this.policy);
    this.soc = status[4].trim() && !hass.states["sensor.vp_soc"]?.attributes?.restored ? Number(status[4]) : NaN;
    this.provider = provider;
    this.session = session;
    if (this.zone !== zone) {
      this.zone = zone;
      this.clock = createClock(zone);
      this.dayKey = "";
    }
    this.priceEntity = prices;
    this.planEntity = plan;
    this.prices = prices?.attributes?.status === "ok" && !prices.attributes.restored && prices.attributes.source === provider
      ? slotsOf(prices, "price") : new Map();
    this.plan = slotsOf(plan, "power_w");
    this.render();
  }

  select(index) {
    this.hover = null;
    this.selected = Math.max(0, Math.min(this.starts.length - 1, index));
    this.render();
  }

  render() {
    if (!this.clock) return;
    this.now = Date.now();
    const today = this.clock.date.format(this.now);
    const tomorrow = new Date(Date.parse(today + "T00:00:00Z") + DAY).toISOString().slice(0,10);
    const both = this.dayMode === 0 && [...this.prices.keys()].some(t => this.clock.date.format(t) === tomorrow);
    const firstDay = this.dayMode === 2 ? tomorrow : today;
    const key = firstDay + (both ? "+" + tomorrow : "");
    if (this.dayKey !== key) {
      this.dayKey = key;
      this.starts = this.clock.quarters(firstDay);
      this.nextDayIndex = both ? this.starts.length : -1;
      if (both) this.starts.push(...this.clock.quarters(tomorrow));
      this.selected = null;
      this.hover = null;
    }
    if (!this.starts.length) return;
    const current = this.starts.indexOf(Math.floor(this.now / QUARTER) * QUARTER);
    const index = this.hover ?? this.selected ?? Math.max(0, current);
    const attributes = this.planEntity?.attributes || {};
    const ready = this.planEntity?.state === "ready" && attributes.valid === true;
    const sameSource = Boolean(attributes.price_source) && attributes.price_source === this.priceEntity?.attributes?.source &&
      (!this.provider || this.provider === attributes.price_source);
    const currentPlan = planForQuarter(this.planEntity, this.priceEntity, this.provider, this.session, this.now);
    const generatedAt = Date.parse(attributes.generated_at);
    const pricesExist = this.starts.some((t) => this.prices.has(t));
    const planExists = currentPlan && this.starts.some((t) => this.plan.has(t));
    const statuses = [new Intl.DateTimeFormat("nl-NL", {
      timeZone: this.zone, weekday: "short", day: "numeric", month: "short",
    }).format(this.starts[0])];
    if (both) statuses.push("t/m " + new Intl.DateTimeFormat("nl-NL",{timeZone:this.zone,day:"numeric",month:"short"}).format(this.starts.at(-1)));
    const source = this.priceEntity?.attributes || {};
    const nowQuarter = Math.floor(this.now / QUARTER) * QUARTER;
    const priceNow = this.prices.get(nowQuarter);
    this.$(".current strong").textContent = priceNow && source.status === "ok" ? EURO.format(priceNow.price) : "—";
    this.$(".current span").textContent = "€/kWh";
    this.$(".current strong").style.color = priceColor(source.status === "ok" ? priceNow?.price : NaN);
    this.$("h2").textContent = "Stroomprijs en accuplan · " + (both ? "vandaag en morgen" : firstDay === today ? "vandaag" : "morgen");
    this.$(".caption").textContent = source.source === "Zonneplan" ? "Kwartierprijzen · inclusief belastingen en btw" : "Kwartierprijzen · €/kWh";
    if (source.source) statuses.push(source.source);
    if (source.status && source.status !== "ok") statuses.push(source.status);
    else if (!pricesExist) statuses.push("Nog geen prijzen voor deze dag");
    if (ready && !sameSource) statuses.push("Wachten op een plan voor deze prijsbron");
    else if (!currentPlan) statuses.push(ready ? "Wachten op een vers kwartierplan" : (attributes.reason || "Nog geen geldig plan"));
    else if (!planExists) statuses.push("Nog geen plan voor deze dag");
    else if (Number.isFinite(generatedAt)) statuses.push("Plan berekend om " + this.clock.time.format(generatedAt));
    const full = currentPlan && [...this.plan].sort(([a],[b]) => a-b).find(([t,slot]) => t+QUARTER>this.now && socOK(slot.soc_end_pct) && slot.soc_end_pct>=100);
    this.$(".full").textContent = !currentPlan ? "" : full ? "100% verwacht op " + this.clock.date.format(full[0]+QUARTER) + " om " + this.clock.time.format(full[0]+QUARTER) + "." : "Het huidige plan bereikt geen 100%.";
    this.$(".meta").textContent = statuses.join(" · ");
    this.shadowRoot.querySelectorAll(".days button").forEach((button, i) => {
      button.setAttribute("aria-pressed", String(this.dayMode === i));
    });
    const canSell = t => {
      const before = t === nowQuarter ? this.soc : this.plan.get(t - QUARTER)?.soc_end_pct;
      return currentPlan && this.lookahead && t >= nowQuarter && saleOpportunity(this.plan.get(t),before);
    };
    const offers = this.starts.filter(canSell);
    const policyLabel = {Uit:"Netverkoop staat uit","Alleen met knop":"Verkoop na bevestiging met de knop",
      "Automatisch na koken":"Automatische verkoop na koken"}[this.policy] || "Verkoopinstelling onbekend";
    const message = !currentPlan ? "Wachten op een actueel plan" : !this.lookahead ? "Verkoopkansen vereisen Vooruit plannen"
      : !planExists ? "Geen plan voor deze periode" : !offers.length ? "Geen verkoopruimte in deze periode"
      : offers.length + (offers.length === 1 ? " mogelijk verkoopkwartier" : " mogelijke verkoopkwartieren");
    this.$(".export").textContent = [policyLabel, message, ...(!this.armed ? ["Proefbedrijf"] : [])].join(" · ");
    const price = this.prices.get(this.starts[index]);
    const slot = currentPlan && this.plan.get(this.starts[index]);
    const begin = this.clock.time.format(this.starts[index]);
    const end = this.clock.time.format(this.starts[index] + QUARTER);
    const repeated = this.starts.some((t,i) => i !== index && this.clock.date.format(t) === this.clock.date.format(this.starts[index]) && this.clock.time.format(t) === begin);
    const zoneLabel = repeated ? " (" + new Intl.DateTimeFormat("nl-NL", {
      timeZone: this.zone, timeZoneName: "shortOffset",
    }).formatToParts(this.starts[index]).find((part) => part.type === "timeZoneName").value + ")" : "";
    const dayLabel = both ? new Intl.DateTimeFormat("nl-NL",{timeZone:this.zone,weekday:"short",day:"numeric"}).format(this.starts[index]) + " " : "";
    const detail = [dayLabel + begin + "–" + end + zoneLabel, price ? "€ " + EURO.format(price.price) + "/kWh" : "prijs ontbreekt"];
    if (slot) {
      const bands = { low: "lage band", middle: "middenband", high: "hoge band" };
      const action = slot.power_w > 0 ? "laden" : "ontladen";
      detail.push(slot.power_w ? WATTS.format(Math.abs(slot.power_w)) + " W " + action + " gepland" : "0 W gepland");
      if (Number.isFinite(slot.soc_end_pct)) detail.push("Verwachte acculading om " + end + " · " + slot.soc_end_pct.toLocaleString("nl-NL") + "%");
      if (bands[slot.band]) detail.push(bands[slot.band]);
      if (slot.load_estimate) detail.push("Huisvraag geschat uit " + slot.load_estimate);
      if (slot.lookahead) {
        if (slot.sale && slot.power_w <= 0) {
          detail.push("verkoopgrens " + Math.ceil(slot.sale.floor_pct) + "% SOC",
            canSell(this.starts[index]) ? (slot.sale.automatic ? "verkoopkans na koken" : "handmatige verkoopkans") : "verwachte acculading te laag voor verkoop");
        } else detail.push("geen verkoopruimte gepland");
      }
    } else detail.push("geen actueel plan voor dit kwartier");
    const summary = detail.join(" · ");
    this.$(".detail").textContent = summary;
    const range = this.$("input");
    range.max = this.starts.length - 1;
    range.value = index;
    range.setAttribute("aria-valuetext", summary);
    const enhanced = this.renderStatistics(currentPlan, canSell, firstDay, today);
    this.$("ha-card").classList.toggle("with-statistics", enhanced);
    this.$(".plot").hidden = !enhanced;
    this.$(".lanes").hidden = !enhanced;
    if (enhanced) this.schedulePosition();
    else this.draw(index, currentPlan, canSell);
  }

  renderStatistics(currentPlan, canSell, firstDay, today) {
    if (!customElements.get(CHART_TAG)) {
      if (this.isConnected && !this.triedChart && this.state.callWS) {
        this.triedChart = true;
        this.$(".chart-retry").hidden = true;
        ensureChart(this.state).then(() => {
          if (!customElements.get(CHART_TAG)) throw Error("Grafiekkaart is nog niet geladen");
          if (this.isConnected) this.render();
        }).catch(() => { this.$(".chart-retry").hidden = false; });
      }
      return false;
    }
    this.$(".chart-retry").hidden = true;
    if (!this.priceEntity || this.config.prices === this.config.plan) return false;
    const quarter = Math.floor(this.now/QUARTER)*QUARTER;
    const configKey = [this.zone,this.dayKey,this.config.prices,this.config.plan].join("|");
    const dataKey = [this.revision,quarter,currentPlan].join("|");
    if (this.chart && this.chartKey===configKey && this.chartDataKey===dataKey && !this.chartRangePending) return true;
    const container = this.$(".statistics");
    try {
      if (!this.chart || this.chartKey!==configKey) {
        const chart = document.createElement(CHART_TAG);
        chart.setConfig(statisticsConfig(this.config.prices,this.config.plan,this.starts.length/4,firstDay!==today,this.rangeGroup));
        this.chartObserver?.disconnect();
        container.replaceChildren(chart);
        this.chart = chart;
        this.chartKey = configKey;
        this.chartRangePending = true;
        if (chart.shadowRoot) {
          this.chartObserver = new MutationObserver(() => this.schedulePosition());
          this.chartObserver.observe(chart.shadowRoot,{subtree:true,childList:true});
        }
      }
      const usablePrices = this.priceEntity.attributes.status === "ok" && !this.priceEntity.attributes.restored &&
        this.priceEntity.attributes.source === this.provider ? this.prices : new Map();
      const data = statisticsPoints(this.starts,usablePrices,this.plan,currentPlan,this.now,this.soc);
      const states = Object.create(this.state.states);
      for (const [id,points] of [[this.config.prices,data.price],[this.config.plan,data.soc]]) {
        const entity = this.state.states[id];
        // Child-local projections: no state writes and no supplier-specific data generators.
        Object.defineProperty(states,id,{value:{...entity,attributes:{...entity?.attributes,vp_chart:points}},enumerable:true});
      }
      this.chart.hass = Object.create(this.state,{states:{value:states},locale:{value:{...this.state.locale,time_zone:"server"}}});
      if (this.chartRangePending) {
        // The day anchor overrides hours_to_show. Send an absolute calendar range
        // through the card's date-picker sync interface, including DST days.
        // Only a range change resets zoom; sensor updates keep the user's view.
        this.chartRangePending = false;
        const chart = this.chart;
        const detail = {group:this.rangeGroup, mode:"custom",
          customStart:new Date(this.starts[0]).toISOString(),
          customEnd:new Date(this.starts.at(-1)+QUARTER).toISOString()};
        // Let a just-attached child register its listener before the first sync.
        queueMicrotask(() => {
          if (chart === this.chart && chart.isConnected)
            window.dispatchEvent(new CustomEvent("sgc-datepicker-sync", {detail}));
        });
      }
      this.chartDataKey = dataKey;
      this.drawBands(currentPlan,canSell);
      return true;
    } catch (error) {
      console.warn("VitaPower: de grafiek kon niet worden opgebouwd.",error);
      container.replaceChildren();
      this.chart = null;
      this.axis = null;
      this.$(".chart-retry").hidden = false;
      return false;
    }
  }

  drawBands(valid, canSell) {
    const lanes = this.shadowRoot.querySelectorAll(".lane");
    this.bandNodes = [];
    for (let lane=0;lane<2;lane++) {
      const fragment = document.createDocumentFragment();
      for (let index=0;index<this.starts.length;index++) {
        const t=this.starts[index], slot=valid && this.plan.get(t);
        const key = !slot ? null : lane===0 ? slot.power_w>0?"charge":slot.power_w<0?"discharge":"idle"
          : this.lookahead && this.granted && t===Math.floor(this.now/QUARTER)*QUARTER ? "sale" : canSell(t)?"offer":null;
        if (!key) continue;
        const seg=document.createElement("i");
        seg.className="seg";
        seg.dataset.mode=key;
        seg.dataset.start=String(t);
        if (key==="offer") seg.style.border="1px dashed "+PLAN_COLORS[key];
        else seg.style.background=PLAN_COLORS[key];
        fragment.append(seg);
        this.bandNodes.push({seg,t});
      }
      lanes[lane].replaceChildren(fragment);
    }
  }

  schedulePosition() {
    cancelAnimationFrame(this.positionFrame);
    this.positionFrame=requestAnimationFrame(() => this.positionStatistics());
  }

  positionStatistics() {
    const plot=this.$(".plot").getBoundingClientRect(), root=this.chart?.shadowRoot;
    const grid=root?.querySelector(".sgc-grid")?.getBoundingClientRect();
    if (!grid?.width || !this.starts?.length) return;
    const zoom=this.$(".plot").clientWidth ? plot.width/this.$(".plot").clientWidth : 1;
    const x0=grid.left-plot.left, x1=grid.right-plot.left;
    const from=this.starts[0], to=this.starts.at(-1)+QUARTER;
    let scale=(x1-x0)/(to-from), t0=from;
    // Read the displayed axis after resizing or zooming; strips follow that exact time scale.
    const labels=[...root.querySelectorAll(".sgc-x-label")].filter(n => /^\d?\d:\d\d$/.test(n.textContent.trim()));
    const ticks=[];let after=from-QUARTER;
    for (const label of labels) {
      const raw=label.textContent.trim().padStart(5,"0");let t=from;
      while (t<=to && !(t>after && this.clock.time.format(t)===raw)) t+=QUARTER;
      if (t>to) continue;
      const svg=label.ownerSVGElement, matrix=label.getScreenCTM?.();
      if (!svg || !matrix) continue;
      const point=svg.createSVGPoint();
      point.x=label.x?.baseVal?.numberOfItems ? label.x.baseVal.getItem(0).value : 0;
      ticks.push({t,x:point.matrixTransform(matrix).x-plot.left});after=t;
    }
    if (ticks.length>=2) {
      const a=ticks[0], b=ticks.at(-1), candidate=(b.x-a.x)/(b.t-a.t);
      if (candidate>0) {scale=candidate;t0=a.t+(x0-a.x)/candidate;}
    }
    this.axis={x0,x1,t0,scale};
    const lanes=this.$(".lanes");
    lanes.style.marginLeft=x0/zoom+"px";
    lanes.style.width=(x1-x0)/zoom+"px";
    for (const {seg,t} of this.bandNodes||[]) {
      const left=Math.max(x0,x0+(t-t0)*scale), right=Math.min(x1,x0+(t+QUARTER-t0)*scale);
      seg.hidden=right<=left;
      seg.style.left=(left-x0)/zoom+"px";
      seg.style.width=Math.max(0,(right-left)/zoom)+"px";
    }
    const marker=this.$(".marker"), t=this.starts[this.selected], x=x0+(t+QUARTER/2-t0)*scale;
    marker.hidden=this.selected===null || x<x0 || x>x1;
    if (!marker.hidden) {
      marker.style.left=x/zoom+"px";marker.style.top=(grid.top-plot.top)/zoom+"px";marker.style.height=grid.height/zoom+"px";
    }
  }

  draw(index, currentPlan, canSell) {
    const canvas = this.$("canvas");
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (width < 100 || !height) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "left";
    const dim = getComputedStyle(this).getPropertyValue("--secondary-text-color").trim() || "#89949e";
    const gridColor = getComputedStyle(this).getPropertyValue("--divider-color").trim() || "#89949e44";
    const left = 48, right = width - 5, top = 23, bottom = height - 40;
    const plot = right - left, count = this.starts.length;
    this.geometry = { left, width: plot };
    const x = (i) => left + i * plot / count;
    const values = this.starts.filter((t) => this.prices.has(t)).map((t) => this.prices.get(t).price);
    let min = values.length ? Math.floor(Math.min(...values) * 100) / 100 : 0;
    let max = values.length ? Math.ceil(Math.max(...values) * 100) / 100 : 1;
    if (max - min < .02) { min -= .01; max += .01; }
    const y = (v) => bottom - (v - min) / (max - min) * (bottom - top);
    ctx.fillStyle = dim;
    ctx.fillText("€/kWh", 0, 12);
    for (let i = 0; i <= 2; i++) {
      const v = min + (max - min) * i / 2;
      ctx.fillStyle = dim;
      if (values.length) ctx.fillText(v.toLocaleString("nl-NL", { maximumFractionDigits: 3 }), 0, y(v) + 4);
      ctx.fillStyle = gridColor;
      ctx.fillRect(left, y(v), plot, 1);
    }
    // Each horizontal segment is one settlement quarter. Missing prices leave the chart empty.
    const stops = ["#43a878","#e4aa39","#d95453"];
    ctx.lineWidth = 2.4;
    const nowQuarter = Math.floor(this.now / QUARTER) * QUARTER;
    for (let i = 0; i < count; i++) {
      const t = this.starts[i], price = this.prices.get(t), previous = this.prices.get(t - QUARTER);
      if (price) {
        const fraction = (price.price - min) / (max - min);
        const color = stops[fraction < .35 ? 0 : fraction < .7 ? 1 : 2];
        ctx.fillStyle = color + "20";
        ctx.fillRect(x(i), y(price.price), x(i+1)-x(i), bottom-y(price.price));
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.moveTo(x(i), previous && i > 0 ? y(previous.price) : y(price.price));
        ctx.lineTo(x(i),y(price.price));
        ctx.lineTo(x(i+1),y(price.price));
        ctx.stroke();
      }
      const slot = currentPlan && this.plan.get(t);
      if (slot) {
        ctx.fillStyle = slot.power_w > 0 ? "#31ae69" : slot.power_w < 0 ? "#f1b62f" : "#82919b";
        ctx.fillRect(x(i), bottom+5, x(i+1)-x(i)+.1, 5);
        if (canSell(t)) {
          ctx.strokeStyle = "#aa83cd";
          ctx.strokeRect(x(i), bottom+13, Math.max(1,x(i+1)-x(i)-1), 3);
        }
        if (this.lookahead && this.granted && t === nowQuarter) {
          ctx.fillStyle = "#ac65dc";
          ctx.fillRect(x(i),bottom+12,x(i+1)-x(i),6);
        }
      }
      if (t === nowQuarter) {
        ctx.fillStyle = dim;
        ctx.fillRect(x(i),top-4,1,bottom-top+15);
        ctx.textAlign = "center";
        ctx.fillText("Nu",Math.min(right-10,Math.max(left+10,x(i))),top-7);
      }
      const time = this.clock.time.format(t);
      const midnight = i === this.nextDayIndex;
      if (midnight) {
        ctx.fillStyle = gridColor;
        ctx.fillRect(x(i),top,1,bottom-top+14);
      }
      const hours = this.nextDayIndex >= 0 ? ["00:00","12:00"] : ["00:00","06:00","12:00","18:00"];
      if (hours.includes(time)) {
        ctx.textAlign = i === 0 ? "left" : "center";
        ctx.fillStyle = dim;
        ctx.fillText(midnight ? "Morgen" : time, x(i), height-5);
      }
    }
    ctx.textAlign = "right"; ctx.fillText("24:00", right, height - 5);
    ctx.fillStyle = dim;
    if (this.selected !== null) ctx.fillRect(x(index + .5), top, 1, bottom - top + 15);
  }
}

VitaPowerPlanCard.graphRevision = GRAPH_REVISION;
if (!customElements.get("vitapower-plan-card")) {
  customElements.define("vitapower-plan-card", VitaPowerPlanCard);
} else if (customElements.get("vitapower-plan-card").graphRevision !== GRAPH_REVISION) {
  requestGraphReload(GRAPH_REVISION);
}
