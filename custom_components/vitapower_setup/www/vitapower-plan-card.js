// Local Home Assistant Lovelace card. All measurements and schedules stay in the browser.
const QUARTER = 15 * 60 * 1000;
const vpCurrent = entity => !entity?.attributes?.restored && !["unknown","unavailable"].includes(entity?.state)
  ? entity?.state : null;
const vpNetEnabled = value => ["Alleen met knop","Automatisch na koken"].includes(value);
const DAY = 24 * 60 * 60 * 1000;
const EURO = new Intl.NumberFormat("nl-NL", {
  minimumFractionDigits: 3, maximumFractionDigits: 4,
});
const WATTS = new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 });
const GRAPH_REVISION = new URL(import.meta.url).searchParams.get("vp_rev") || "unversioned";
let graphReloadTimer, graphReloadTarget;

// A renamed sensor remains discoverable through the integration marker.
// Legacy installations have the default id but no marker yet.
function vpPanel(states) {
  const previous = states["sensor.vp_bediening"];
  if (previous?.attributes?.vitapower_panel === true) return previous;
  let found;
  for (const id in states) {
    if (!id.startsWith("sensor.") || states[id]?.attributes?.vitapower_panel !== true) continue;
    if (found) return undefined;
    found = states[id];
  }
  return found ?? previous;
}

function graphUpdateRevision(hass) {
  const panel = vpPanel(hass.states || {});
  const revision = vpCurrent(panel) && panel.attributes?.vitapower_panel &&
    panel.attributes.vitapower_graph_revision;
  return /^[a-f0-9]{16}$/.test(revision || "") ? revision : null;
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
// Home Assistant loads the separate chart resource when the user installs it.
// The local canvas also works while it is absent or loading.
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
        <button class="chart-retry" type="button" hidden>Statistics Graph Chart Card opnieuw controleren</button>
        <input type="range" min="0" step="1" aria-label="Kies een kwartier">
        <p class="detail" aria-live="polite"></p>
      </ha-card>`;
    this.$ = (selector) => this.shadowRoot.querySelector(selector);
    this.$(".chart-retry").onclick = () => { this.render(); };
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
    const panel = vpPanel(hass.states);
    const block = vpCurrent(panel) && panel.attributes?.sale_block;
    const saleBlock = typeof block === "string" ? block : "";
    const extra = [...status,saleBlock].join("|");
    if (this.zone === zone && this.priceEntity === prices && this.planEntity === plan &&
        this.provider === provider && this.session === session && this.extra === extra) return;
    this.revision = (this.revision || 0) + 1;
    this.extra = extra;
    this.saleBlock = saleBlock;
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
    const blocked = this.armed && vpNetEnabled(this.policy) && !this.granted && this.saleBlock;
    this.$(".export").textContent = [policyLabel, message, !this.armed && "Proefbedrijf",
      blocked && "Accuverkoop nu geblokkeerd. " + blocked].filter(Boolean).join(" · ");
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
      this.$(".chart-retry").hidden = false;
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

// Tijdelijke bediening. All power requests go through the installation service.
// Presets are browser-local form values. They never contain a confirmation or action.
const VP_SOURCES = {
  charge: {
    mixed: ["Zon en net", "Het gekozen vermogen is het totaal. Het net vult het zonneoverschot aan."],
    solar: ["Alleen zonneoverschot", "Laad alleen uit gemeten overschot, met een kleine marge."],
    grid: ["Netstroom plus beschikbare zon", "Dit vermogen geldt voor de netbijdrage. Zonneoverschot komt erbij."],
  },
  sell: {
    surplus: ["Alleen accuoverschot", "De planner houdt energie voor het huis en de avondreserve apart."],
    solar: ["Alleen zonneoverschot", "De accu blijft in rust. De zonnepanelen leveren hun overschot aan het net."],
    fixed: ["Vast naar het net", "De accu compenseert ook de huisvraag binnen de ingestelde grenzen."],
    max: ["Maximaal naar het net", "Verkoop tot de ingestelde ondergrens, binnen de beschikbare ruimte."],
  },
};
const VP_MODES = [
  ["Automatisch", "Automatisch", "calendar-clock"],
  ["charge", "Laden", "battery-charging"],
  ["Ontladen", "Ontladen", "home-lightning-bolt"],
  ["Stand-by", "Rust", "pause-circle-outline"],
  ["sell", "Verkopen", "transmission-tower-export"],
  ["settings", "Reserve", "battery-heart-outline"],
  ["NOM", "NOM · Nul op de meter", "swap-horizontal"],
];
const VP_SHORTCUTS = [
  ["Bijladen tot 15%", {kind:"charge", source:"mixed", power_w:800, target_pct:15}],
  ["Vol laden", {kind:"charge", source:"mixed", power_w:0, target_pct:100}],
  ["Zon laden", {kind:"charge", source:"solar", power_w:0, minutes:60}],
  ["Accuoverschot verkopen", {kind:"sell", source:"surplus", power_w:0, quarter_end:true}],
  ["Maximaal verkopen dit kwartier", {kind:"sell", source:"max", power_w:0, quarter_end:true}],
];
const vpFmt = (value, suffix, decimals=1) => Number.isFinite(value)
  ? value.toLocaleString("nl-NL", {maximumFractionDigits:decimals}) + suffix : "—";
const vpPrice = value => Number.isFinite(value) ? "€ " + EURO.format(value) + "/kWh" : "tarief onbekend";
const vpCash = value => Number.isFinite(value)
  ? value.toLocaleString("nl-NL", {style:"currency", currency:"EUR", maximumFractionDigits:3}) : "—";
const vpForcedSale = (kind, source) => kind === "sell" && ["fixed","max"].includes(source);
const vpSeparateLimit = a => a?.active && a.kind === "charge" && a.stop_pct != null;
const vpHasMaximum = a => Number.isFinite(a?.maximum_pct) && a.maximum_pct > 0 && a.maximum_pct <= 100;
const vpCommandId = id => typeof id === "string" && id.trim() ? {command_id:id} : {};
const vpStopLevel = value => Math.ceil(value * 2.5 - 1e-8) / 2.5;
const vpPercent = value => (Number.isFinite(value) ? Math.max(0, Math.min(100,value)) : 0) + "%";
const VP_COOKER = "input_text.vp_kookstatus";

// Only a present, non-restored helper in the initial state can be configured
// here. A missing helper or a sensor with no reading never implies consent.
function vpCooker(states) {
  const config = states[VP_COOKER];
  if (!config || config.attributes?.restored || typeof config.state !== "string" ||
      config.state === "unavailable") return "missing";
  if (config.state === "unknown") return "unset";
  if (config.state === "") return "none";
  const state = config.state.startsWith("binary_sensor.") && vpCurrent(states[config.state]);
  return state === "on" || state === "off" ? state : "offline";
}

function vpVersion(value) {
  if (typeof value !== "string") return false;
  const match = /^([0-9]{1,4})\.([0-9]{1,6})\.([0-9]{1,6})(?:(?:b|rc)[1-9][0-9]{0,5})?$/.exec(value);
  return !!match && (+match[1] < 1000 || (+match[1] >= 2027 && /^[1-9]$|^1[0-2]$/.test(match[2]) &&
    String(+match[3]) === match[3]));
}

function vpPackage(states) {
  const panel = vpPanel(states);
  if (!vpCurrent(panel) || panel.attributes?.vitapower_panel !== true) return "onbekend";
  const installed = panel.attributes.package_version;
  return vpVersion(installed) ? installed : "niet bevestigd";
}

// NOM is a persistent selector mode, never a temporary charge or sale.
// A cached card or an upgraded selector alone cannot authorise this choice.
// null hides the extra row on older installs, a reason keeps it disabled.
function vpNomBlock(states, installed) {
  const selector = states["input_select.vp_mode"], mode = vpCurrent(selector);
  const options = selector?.attributes?.options;
  if (!mode || !Array.isArray(options) || !options.includes(mode) ||
      !options.includes("NOM") || !options.includes("Automatisch")) return null;
  const panel = vpPanel(states);
  const a = vpCurrent(panel) && panel.attributes;
  if (a?.nom_supported !== true) return "NOM niet beschikbaar bij deze accudriver";
  if (installed !== "onbekend" && !vpVersion(installed)) return "Controleer de pakketupdate";
  if (vpCurrent(states["input_boolean.vp_control_enabled"]) !== "on") return "Sturing uit";
  if (a.active !== false) return "Stop eerst de tijdelijke opdracht via Automatisch";
  if (a.ev_enabled === true && a.ev_limit_w !== null) return "Laadpaalvoorrang";
  if (typeof a.nom_block !== "string") return "Wacht op de regeling";
  if (a.nom_block) return a.nom_block;
  if (!Number.isFinite(a.soc_pct) || !Number.isFinite(a.minimum_pct) ||
      a.soc_pct < 0 || a.soc_pct > 100 || a.minimum_pct < 0 || a.minimum_pct >= 100) return "Meting ontbreekt";
  // At the reserve, solar charging must remain possible.
  return "";
}

function vpRequest(kind, fields) {
  if (!Object.hasOwn(VP_SOURCES, kind) || !Object.hasOwn(VP_SOURCES[kind], fields.source))
    throw Error("Kies hoe je wilt laden of verkopen.");
  const {source} = fields;
  const solarSale = kind === "sell" && source === "solar";
  const power = solarSale || source === "max" ? 0 : Number(fields.power_w);
  if (!Number.isInteger(power) || power % 10 || power < 0 || power > 3680 || (source === "fixed" && !power) || fields.power_w === "")
    throw Error("Vul een vermogen van 10 t/m 3.680 W in, in stappen van 10 W.");
  const result = {kind, source, power_w:power};
  for (const [key, low, high] of [["minutes",1,1440],["target_pct",0,100],["energy_kwh",0.01,100]]) {
    if (fields[key] == null || fields[key] === "" || (solarSale && key === "target_pct")) continue;
    const n = Number(fields[key]);
    if (!Number.isFinite(n) || n < low || n > high || (key === "minutes" && !Number.isInteger(n)))
      throw Error("Controleer de grenswaarden van je opdracht.");
    result[key] = n;
  }
  if (fields.end_time) {
    if (typeof fields.end_time !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(fields.end_time))
      throw Error("Kies een geldige eindtijd.");
    result.end_time = fields.end_time;
  }
  if (fields.quarter_end === true) result.quarter_end = true;
  if (!result.minutes && !result.end_time && !result.quarter_end && !result.energy_kwh && result.target_pct == null)
    throw Error("Kies minimaal één eindvoorwaarde.");
  return result;
}

function vpShortcuts(raw) {
  const items = [];
  try {
    for (const [name, data] of JSON.parse(raw).slice(0,12)) {
      if (typeof name !== "string" || !name.trim()) continue;
      try { items.push([name.slice(0,38), vpRequest(data.kind, data)]); } catch { /* obsolete shortcut */ }
    }
  } catch { /* Storage may be disabled or corrupt. */ }
  return items;
}

// An advisory estimate only. The service validates every limit independently.
function vpWindow(request, zone, now) {
  let ms = (request.minutes || 1440) * 60000;
  if (request.quarter_end) ms = Math.min(ms, QUARTER - now % QUARTER);
  if (request.end_time) {
    const {time} = createClock(zone);
    const minutes = wall => Number(wall.slice(0,2))*60 + Number(wall.slice(-2));
    const delta = minutes(request.end_time) - minutes(time.format(now));
    const left = (delta > 0 ? delta : delta+1440)*60000 - now%60000;
    // Skip this estimate if a clock change makes wall-clock subtraction unsafe.
    if (time.format(now + left) === request.end_time) ms = Math.min(ms,left);
  }
  return ms;
}

// Only an explicit manual charge goal gets a hardware step of headroom,
// and only when the current installation actually reports enough room.
function vpLimitChoice(raw, a) {
  if (raw === "" || raw == null) return null;
  const soc = a?.soc_pct;
  if (!Number.isFinite(soc) || soc < 0 || soc > 100)
    return {error:"Wacht op een actuele acculading."};
  const first = Math.max(25, Math.floor(soc * 2.5) + 1);
  const last = vpHasMaximum(a) ? Math.floor(a.maximum_pct * 2.5) : 250;
  if (first > last)
    return {error:"De accu zit al op de hoogste haalbare laadstap."};
  const stop = Number(raw);
  const step = Math.round(stop * 2.5);
  if (step / 2.5 === stop && step >= first && step <= last)
    return vpHasMaximum(a) && step < last ? {stop, limit:(step + 1) / 2.5} : {stop};
  const near = !Number.isFinite(stop) || stop < first / 2.5 ? first : Math.min(last,stop * 2.5);
  const choices = [...new Set([Math.floor(near), Math.ceil(near)])].map(n => n / 2.5);
  const error = stop <= soc || stop < 10 ? "Kies een hoger laaddoel van minstens " + vpFmt(first / 2.5,"%") + "."
    : stop > last / 2.5 ? "Kies een laaddoel van maximaal " + vpFmt(last / 2.5,"%") + "."
    : "De accu meet in stappen van 0,4 procentpunt. Kies een passende waarde voor je laaddoel.";
  return {error, choices};
}

function vpQuantity(request, a, zone, limitW, now=Date.now()) {
  const {source, kind, energy_kwh:goal, target_pct:target} = request;
  const charge = kind === "charge";
  if (!goal || (!charge && source === "solar")) return "";
  const reasons = [];
  // With optional PV in addition to grid power only the total limit is a ceiling.
  const watts = Math.min(charge ? limitW : 3680, source === "grid" ? 3680 : request.power_w || 3680);
  const possible = watts * vpWindow(request,zone,now) / 3600000000;
  if (goal > possible + 1e-8)
    reasons.push("Bij " + vpFmt(watts," W",0) + " past er in de beschikbare tijd ongeveer " +
      vpFmt(possible," kWh",3) + ".");
  const capacity = a.capacity_kwh;
  if (Number.isFinite(capacity) && capacity > 0 && Number.isFinite(a.soc_pct)) {
    const lower = source === "surplus" ? a.sale_floor_pct : a.minimum_pct;
    const pct = charge ? vpStopLevel(target ?? 100) - a.soc_pct
      : a.soc_pct - vpStopLevel(Math.max(lower, target ?? 0));
    const room = capacity * Math.max(0,pct) / 100;
    if (goal > room + 1e-8)
      reasons.push("Bij " + vpFmt(capacity," kWh",2) + " accucapaciteit is er tot de grens naar schatting " +
        vpFmt(room," kWh",3) + (charge ? " opslagruimte. Laadverlies komt erbij." : " uit de accu beschikbaar."));
  }
  if (!reasons.length) return "";
  if (!charge) reasons.push("Bij verkoop telt teruggeleverde zonnestroom ook mee.");
  return vpFmt(goal," kWh",2) + " is mogelijk te veel. " + reasons.join(" ") + " Bedoel je Wh? 100 Wh is 0,1 kWh.";
}

function vpSession(a, zone) {
  if (!(a?.session_count > 1) || !Number.isFinite(a.session_kwh)) return "";
  const since = Number.isFinite(a.session_started_ts)
    ? " vanaf " + createClock(zone).time.format(a.session_started_ts * 1000) : "";
  const money = Number.isFinite(a.session_eur) ? vpCash(a.session_eur) + " (schatting)" : "bedrag onbekend";
  return ["Hele sessie" + since, a.session_count + " opdrachten", vpFmt(a.session_kwh," kWh",3), money].join(" · ");
}

const VP_FORM = `
<style>
  :host { display:block; color:var(--primary-text-color); font:inherit; }
  * { box-sizing:border-box }
  [hidden] { display:none!important }
  ha-card { display:block; padding:16px; container-type:inline-size }
  h2,h3,p { margin:0; overflow-wrap:anywhere }
  h2 { font-size:1.15rem; font-weight:600; line-height:1.35 }
  .identity { display:flex; flex-wrap:wrap; gap:6px 10px; align-items:center }
  #package { font-size:.84rem; font-weight:600; line-height:1.4; font-variant-numeric:tabular-nums;
    background:color-mix(in srgb,var(--primary-color) 10%,transparent); color:inherit;
    border:1px solid color-mix(in srgb,var(--primary-color) 32%,transparent);
    border-radius:8px; padding:2px 8px; max-width:100%; overflow-wrap:anywhere }
  #technical { margin-top:8px; border-top:1px solid var(--divider-color,#aaa6) }
  #technical summary { font-weight:500; padding-bottom:4px }
  #technical dl { display:grid; grid-template-columns:auto minmax(0,1fr); gap:5px 10px; margin:6px 0 0 }
  #technical dd { margin:0; color:var(--primary-text-color); overflow-wrap:anywhere; font-variant-numeric:tabular-nums }
  h3 { margin-top:18px; font-size:.98rem; font-weight:600 }
  .row,.pair { display:flex; align-items:center; justify-content:space-between; gap:10px }
  .pair>* { flex:1; min-width:0 }
  #reserve .pair { align-items:flex-end }
  .label,.small,summary { color:var(--secondary-text-color); font-size:.85rem; line-height:1.45 }
  summary { cursor:pointer; padding:10px 0 }
  .small { margin-top:5px }
  button,select,input { font:inherit; color:inherit; border-radius:10px; min-height:44px; margin:0; border:1px solid var(--divider-color,#aaa6); background:var(--card-background-color,#fff); padding:9px 11px }
  button,select,input[type=checkbox] { cursor:pointer }
  button { font-size:.9rem; font-weight:500; line-height:1.25; overflow-wrap:anywhere }
  button:hover { background:var(--secondary-background-color) }
  button:focus-visible,input:focus-visible,select:focus-visible { outline:2px solid var(--primary-color); outline-offset:2px }
  button:disabled { opacity:.5; cursor:default }
  button.cta { background:var(--primary-color,#0073a9); color:var(--text-primary-color,#fff); font-weight:600 }
  .danger { color:var(--error-color,#c43830) }
  #mode { display:inline-block; padding:4px 10px; background:color-mix(in srgb,var(--primary-color) 16%,transparent); border-radius:20px; font-weight:600 }
  #soc { font-variant-numeric:tabular-nums; font-size:clamp(1.45rem,7cqi,1.95rem); font-weight:650; white-space:nowrap }
  .level { margin-top:10px; min-height:39px }
  #bar { position:relative; margin:12px 0 8px; height:9px; border-radius:9px; background:var(--divider-color,#aaa6) }
  #fill { background:var(--primary-color,#039be5); border-radius:inherit; height:100% }
  #bar i { position:absolute; top:-3px; height:15px; width:3px; transform:translateX(-50%); background:currentColor; border-radius:4px }
  #bar #floor { background:var(--warning-color,#ef9f27) }
  .legend { flex-wrap:wrap; gap:3px 8px; font-size:clamp(.74rem,3.35cqi,.86rem); color:var(--secondary-text-color) }
  #summary { margin-top:14px; padding:10px 12px; background:var(--secondary-background-color); border-radius:10px; border-left:4px solid var(--primary-color) }
  #summary[data-peak="blocked"] { border-color:var(--warning-color,#ef9f27) }
  #summary[data-peak="allowed"] { border-color:var(--success-color,#22ad88) }
  #summary p:first-child,#summary p[hidden]+p { margin-top:0 }
  #peak { font-weight:600; line-height:1.4 }
  .modes { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:9px; margin:14px 0 6px }
  .modes button { display:grid; grid-template-columns:auto minmax(0,1fr); align-content:center; gap:3px 10px; font-size:1rem; font-weight:600; padding:13px 11px; text-align:left; border-radius:13px }
  .modes ha-icon { grid-row:1 / 3; align-self:center; color:color-mix(in srgb,var(--ink) 82%,currentColor); --mdc-icon-size:28px; --ha-icon-size:28px }
  .modes button:nth-child(1) { --ink:#20ace9 }
  .modes button:nth-child(2) { --ink:#20c395 }
  .modes button:nth-child(3) { --ink:#f4ac36 }
  .modes button:nth-child(4) { --ink:#a18af4 }
  .modes button:nth-child(5) { --ink:#fd905d }
  .modes button:nth-child(6) { --ink:#599fe8 }
  .modes button.nom { --ink:#13b6a7; grid-column:1 / -1; grid-template-columns:auto minmax(0,1fr) }
  .modes button.nom ha-icon { grid-row:1 / 3; margin-bottom:0 }
  .modes button[aria-pressed=true] { border-color:var(--primary-color); background:color-mix(in srgb,var(--primary-color) 13%,transparent) }
  .modes small { color:var(--secondary-text-color); font-size:.81rem; line-height:1.35; font-weight:400 }
  .modes button:disabled { opacity:1; background:var(--secondary-background-color); border-style:dashed }
  .modes button:disabled ha-icon { color:var(--secondary-text-color) }
  @container (max-width:390px) {
    .modes button { grid-template-columns:1fr; padding:10px; font-size:.91rem }
    .modes ha-icon { grid-row:auto; margin-bottom:3px }
    .modes small { font-size:.78rem }
  }
  @container (max-width:235px) { .modes { grid-template-columns:1fr } }
  #live { margin-top:14px; padding:12px; border-radius:12px; background:var(--secondary-background-color) }
  #reading { margin:0 0 12px }
  #live strong { font-size:1rem; font-variant-numeric:tabular-nums }
  .stats { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:12px 0 }
  .stats span { display:block }
  progress { width:100%; height:9px; accent-color:var(--primary-color) }
  #shortcuts summary { color:inherit; font-size:.95rem; font-weight:600 }
  #presets { display:flex; flex-wrap:wrap; gap:7px }
  #presets button { font-size:.84rem; max-width:100%; min-width:0 }
  .saved { display:flex; flex:1 1 100%; gap:7px }
  .saved button:first-child { flex:1; text-align:left }
  dialog { margin:auto; max-height:92dvh; width:min(95vw,455px); background:var(--card-background-color,#fff); color:var(--primary-text-color); border:none; border-radius:18px; padding:0; box-shadow:0 14px 72px #0005; overscroll-behavior:contain; color-scheme:inherit }
  dialog::backdrop { background:#080e16ac; backdrop-filter:blur(3px) }
  form { padding:0 18px }
  header,footer { position:sticky; z-index:1; padding:12px 0; background:var(--card-background-color,#fff) }
  header { top:0; border-bottom:1px solid var(--divider-color) }
  footer { bottom:0; border-top:1px solid var(--divider-color); margin-top:14px }
  footer button { width:100%; margin-top:7px }
  #autoStop { text-align:center; color:inherit }
  #cancel { background:color-mix(in srgb,var(--primary-color) 10%,transparent); border-color:transparent }
  #cancel:hover { background:color-mix(in srgb,var(--primary-color) 19%,transparent) }
  #blocked { font-size:.9rem; line-height:1.4; font-weight:500 }
  #noCooker { margin-top:8px; width:100% }
  dialog { scroll-padding-block:65px 190px }
  @media(max-height:540px) { header,footer { position:static } dialog { scroll-padding-block:10px } }
  label { display:block; font-size:.9rem; line-height:1.4; margin-top:11px }
  input,select { display:block; width:100%; min-width:0; font-size:16px; margin-top:4px; text-overflow:ellipsis }
  input[type=checkbox] { width:20px; height:20px; min-height:auto; margin:0; flex:none; accent-color:var(--primary-color) }
  label.check { display:flex; align-items:center; min-height:40px; gap:10px }
  .note { border-left:3px solid var(--primary-color); background:var(--secondary-background-color); padding:10px; margin-top:12px; font-size:.9rem; line-height:1.45 }
  #consent,#quantityWarning,#targetHint[data-near="true"],#dischargeNotice { border-color:var(--warning-color,#ed9e00) }
  #dischargeNotice { border-radius:8px; background:color-mix(in srgb,var(--warning-color,#ed9e00) 12%,transparent) }
  #dischargeReading { margin-top:4px; font-variant-numeric:tabular-nums }
  #targetOptions { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px }
  #session,#pauseHint { font-weight:500; line-height:1.4; margin-top:8px }
  #session { font-variant-numeric:tabular-nums }
  [role=alert]:not(:empty) { color:var(--error-color,#c43830); margin:8px 0; font-weight:500 }
  #presetName { flex:2 }
  #notice { max-height:17dvh; overflow:auto }
  @media(max-width:360px) { form { padding:0 12px } input,select { padding-inline:6px } }
</style>
<ha-card>
  <div class="identity"><h2>Accubediening</h2><span id="package">Pakket onbekend</span></div>
  <div class="row level">
    <div><span id="mode" aria-label="Gekozen accustand"></span><p id="context" class="small"></p></div>
    <strong id="soc"></strong>
  </div>
  <div id="bar" aria-hidden="true"><div id="fill"></div><i id="minimum"></i><i id="floor"></i></div>
  <div class="row legend"><span id="minLabel"></span><span id="floorLabel"></span><span id="resumeLabel"></span></div>
  <div id="summary">
    <p id="peak" hidden></p>
    <p id="state" class="small"></p>
    <p id="modeInfo" class="small" hidden></p>
  </div>
  <section id="dischargeNotice" class="note" hidden>
    <strong id="dischargeTitle" role="status"></strong>
    <p id="dischargeReading"></p>
    <p id="dischargeReason"></p>
  </section>
  <div class="modes"></div>
  <p id="shadowValue" hidden></p>
  <p id="session" hidden></p>
  <p id="result" class="small" hidden></p>
  <p id="error" role="alert"></p>
  <section id="live" hidden>
    <div class="row"><b id="title"></b><strong id="actual"></strong></div>
    <p class="small" id="goal"></p>
    <p id="pauseHint" hidden></p>
    <progress aria-label="Verstreken tijd" max="100" value="0"></progress>
    <div class="stats">
      <div><span class="label" id="energyLabel"></span><strong id="energy"></strong></div>
      <div><span class="label" id="amountLabel"></span><strong id="amount"></strong></div>
      <div><span class="label">Resterend, geschat</span><strong id="remaining"></strong></div>
      <div><span class="label">Uiterlijk tot</span><strong id="deadline"></strong></div>
    </div>
    <p class="small" id="reading"></p>
    <div class="pair"><button id="edit">Aanpassen</button><button id="stop" class="danger">Stoppen</button></div>
    <p class="small">Na afloop weer automatisch</p>
  </section>
  <details id="shortcuts" open><summary>Snelkeuzes</summary><div id="presets"></div>
    <p class="small">Een keuze opent de instellingen. Start pas na jouw bevestiging.</p>
  </details>
  <details id="technical"><summary>Technische informatie</summary>
    <dl class="small">
      <dt>Pakketversie</dt><dd id="packageVersion"></dd>
      <dt>Accudriver</dt><dd id="driverVersion"></dd>
    </dl>
  </details>
</ha-card>
<dialog aria-labelledby="heading">
<form>
  <header><h2 id="heading"></h2></header>
  <p class="note" id="change" role="status" hidden></p>
  <section id="options">
    <p class="small" id="now"></p>
    <section class="note" id="cookerChoice" hidden>
      <strong>Gebruik je een kooksensor?</strong>
      <p id="cookerHint">Koppel hem bij Prijsbron en regeling. Zonder sensor controleer je zelf of het koken klaar is. Deze keuze start geen verkoop.</p>
      <button type="button" id="noCooker" aria-describedby="cookerHint">Geen kooksensor gebruiken</button>
    </section>
    <label><span id="method"></span><select name="source"></select></label>
    <p class="small" id="sourceHint"></p>
    <label id="limit"><span id="powerLabel"></span><select name="watts"></select></label>
    <label id="ownLimit" hidden>Eigen vermogen in W<input name="power_w" type="number" min="10" max="3680" step="10" inputmode="numeric"></label>
    <h3>Wanneer stoppen?</h3>
    <p class="small">Vul één of meer grenzen in. De eerste die je bereikt telt. Na uiterlijk 24 uur stopt de opdracht altijd.</p>
    <div class="pair">
      <label id="goalField">Acculading (%)<input name="target_pct" aria-describedby="targetHint" type="number" min="0" max="100" step="0.1" inputmode="decimal" placeholder="Optioneel"></label>
      <label>Hoeveelheid (kWh)<input name="energy_kwh" type="number" min="0.01" max="100" step="0.01" inputmode="decimal" placeholder="Optioneel" aria-describedby="unitHint"></label>
    </div>
    <p class="small" id="unitHint">100 Wh = 0,1 kWh. Laat dit veld leeg als alleen tijd of acculading telt.</p>
    <p class="note" id="targetHint" role="status" aria-atomic="true" hidden></p>
    <div id="targetOptions" hidden></div>
    <div class="pair">
      <label>Minuten<input name="minutes" type="number" min="1" max="1440" inputmode="numeric" placeholder="1 – 1440"></label>
      <label>Eindtijd<input name="end_time" type="time"></label>
    </div>
    <label class="check"><input type="checkbox" name="quarter_end">Einde van dit kwartier</label>
    <p class="small" id="zone"></p>
    <p class="note" id="preview"></p>
    <section id="quantityWarning" class="note" hidden>
      <strong>Controleer de hoeveelheid</strong>
      <p id="quantityReason"></p>
      <label class="check"><input name="quantity_ok" type="checkbox" aria-describedby="quantityReason">Ik wil deze hoeveelheid toch gebruiken.</label>
    </section>
    <section id="consent" class="note" hidden>
      <strong>Let op bij verkoop</strong>
      <p id="economy"></p>
      <label class="check"><input name="override" type="checkbox">Ik wil ook verkopen als dit financieel ongunstig is.</label>
    </section>
    <details>
      <summary>Bewaar als persoonlijke snelkeuze</summary>
      <div class="pair"><input id="presetName" aria-label="Naam snelkeuze" maxlength="38" placeholder="Naam snelkeuze"><button id="save" type="button">Bewaren</button></div>
      <p class="small">Alleen voor jou in deze browser. Bevestigingen worden nooit opgeslagen.</p>
    </details>
  </section>
  <section id="reserve" hidden>
    <div class="pair">
      <label>Minimum (%)<input name="minimum_pct" type="number" min="10" max="95" required inputmode="numeric"></label>
      <label id="peakField">Piekgrens (%)<input name="peak_floor_pct" type="number" min="10" max="95" step="1" required inputmode="numeric" aria-describedby="peakPolicy"></label>
    </div>
    <p class="small" id="peakPolicy"></p>
    <label class="check"><input name="enabled" type="checkbox">Automatisch bijladen</label>
    <p class="note" id="policy"></p>
    <div class="pair">
      <label>Marge (%-punt)<input name="margin_pct" type="number" min="0.4" max="5" step="0.1" required inputmode="decimal"></label>
      <label>Vermogen (W)<input name="recovery_limit_w" type="number" min="100" max="3680" step="10" required inputmode="numeric"></label>
    </div>
    <div class="pair">
      <label>Wachttijd (s)<input name="delay_s" type="number" min="0" max="300" required inputmode="numeric"></label>
      <label>Max. uitstel (min)<input name="wait_min" type="number" min="0" max="120" required inputmode="numeric"></label>
    </div>
    <p class="small">Uitstel kan alleen als er ruim voldoende lading overblijft tot het geplande laadmoment. Kies 0 om meteen na de wachttijd bij te laden.</p>
  </section>
  <footer>
    <p role="alert" id="notice"></p><p id="saved" role="status"></p>
    <p id="blocked" role="status"></p>
    <p id="autoStop" class="small">Stopt vanzelf zodra het eerste doel is bereikt.</p>
    <button class="cta" type="button" id="submit"></button>
    <button id="cancel" type="button">Sluiten</button>
  </footer>
</form>
</dialog>`;

const VP_RESERVE = ["minimum_pct","margin_pct","recovery_limit_w","delay_s","wait_min"];
const vpPeakFloor = n => Number.isInteger(n) && n >= 10 && n <= 95;

// Keep mixed-version updates compatible. Never invent a setting on a legacy panel.
function vpReserve(a) {
  const cfg = Object.fromEntries(VP_RESERVE.map(key => [key,a[key]]));
  cfg.minimum_pct = a.configured_pct ?? a.minimum_pct;
  cfg.enabled = a.enabled === true;
  if (vpPeakFloor(a.peak_floor_pct)) cfg.peak_floor_pct = a.peak_floor_pct;
  return cfg;
}

// The decision snapshot can be 15 s behind the one-second W meter. Both
// carry the same source time. The job's actual_w has no such timestamp,
// and during a sale it represents net grid export, not inverter power.
function vpLiveAC(meter, status, start = 0) {
  const now = Date.now() / 1000;
  const fresh = (at, w) => Number.isFinite(at) && at >= start && at <= now + 1 &&
    now - at <= 5 && Number.isFinite(w) && Math.abs(w) <= 4500;
  let sample;
  if (meter) {
    const raw = vpCurrent(meter);
    // An invalid live meter must not revive an earlier decision snapshot.
    if (meter.attributes?.unit_of_measurement !== "W" || typeof raw !== "string" ||
        !raw.trim() || !Number.isFinite(Number(raw))) return;
    const at = meter.attributes.source_reported_ts, w = Number(raw);
    if (fresh(at, w)) sample = {at, w:w || 0, live:true};
  }
  if (vpCurrent(status)) {
    const {ac_reported_at:at, measured_ac_w:w} = status.attributes || {};
    if (fresh(at, w) && (!sample || at > sample.at)) sample = {at, w:w || 0, live:!!sample};
  }
  return sample;
}

// Only the controller knows whether a confirmed request remained unfulfilled.
// During a deliberate recovery pause the current request may already be 0 W.
function vpDischargeTitle(a, master, mode, actual, confirmed) {
  const watch = a?.discharge_watch;
  if (!watch || master !== "on" || !["Automatisch","Ontladen","NOM","Verkopen"].includes(mode) ||
      (a.active && a.kind === "charge") || actual === "Laden" || confirmed > 0) return "";
  if (mode === "Automatisch" && !a.active) {
    if (watch.status === "near_floor" && watch.fault === true) return "Geen afgifte vlak boven de ontlaadgrens";
    if (watch.status === "retry_wait") return "Ontlading blijft uit. Wachten op een nieuwe poging.";
    if (watch.status === "retry") return "Nieuwe ontlaadpoging bezig";
  }
  if (watch.fault !== true) return "";
  if (watch.status === "blocked") return "Hervatting van ontladen geblokkeerd";
  if (watch.status === "stalled" && actual !== "Rust" && confirmed !== 0) return "Ontlading blijft uit";
  return "";
}

class VitaPowerBediening extends HTMLElement {
  setConfig() {}
  getCardSize() { return (this.data?.active ? 16 : 12) + (this.nomBlock != null ? 2 : 0); }
  getGridOptions() { return {columns:12, rows:"auto"}; }
  find(selector) { return this.shadowRoot.querySelector(selector); }
  put(id, text) {
    const node = this.find("#" + id);
    if (node.textContent !== text) node.textContent = text;
  }
  button(name, action) {
    const el = document.createElement("button");
    el.type = "button";
    el.textContent = name;
    el.onclick = action;
    return el;
  }
  constructor() {
    super();
    this.attachShadow({mode:"open"});
    this.shadowRoot.innerHTML = VP_FORM;
    this.dialog = this.find("dialog");
    this.form = this.find("form");
    this.fields = this.form.elements;
    this.form.onsubmit = event => event.preventDefault();
    this.fieldChanged = field => {
      if (field === this.fields.target_pct) this.presetGoal = null;
      if (![this.fields.override,this.fields.quantity_ok,this.find("#presetName")].includes(field)) {
        this.fields.override.checked = false;
        this.fields.quantity_ok.checked = false;
      }
      this.put("notice", "");
      this.put("saved", "");
      this.updateDialogPreview();
    };
    this.form.oninput = event => this.fieldChanged(event.target);
    this.find("#cancel").onclick = () => this.dialog.close();
    this.find("#submit").onclick = () => this.submit();
    this.find("#noCooker").onclick = () => this.confirmNoCooker();
    this.find("#save").onclick = () => this.savePreset();
    this.find("#stop").onclick = () => this.stop();
    this.find("#edit").onclick = () => this.open(this.data.kind, this.data);
    this.modes = new Map();
    this.captions = new Map();
    for (const [mode, label, icon] of VP_MODES) {
      const button = this.button(label, () => this.choose(mode));
      if (mode === "NOM") {
        button.setAttribute("class", "nom");
        button.hidden = button.disabled = true;
      }
      const caption = document.createElement("small");
      caption.id = "hint-" + mode;
      button.setAttribute("aria-label", label);
      button.setAttribute("aria-describedby", caption.id);
      const glyph = document.createElement("ha-icon");
      glyph.setAttribute("icon", "mdi:" + icon);
      glyph.setAttribute("aria-hidden", "true");
      button.prepend(glyph);
      button.append(caption);
      this.find(".modes").append(button);
      this.modes.set(mode, button);
      this.captions.set(mode, caption);
    }
  }
  dischargeBlock() {
    const a = this.data;
    if (this.master !== "on") return "Sturing uit";
    if (!Number.isFinite(a?.soc_pct) || !Number.isFinite(a.minimum_pct)) return "Meting ontbreekt";
    return a.soc_pct <= vpStopLevel(a.minimum_pct) ? "Minimum bereikt" : "";
  }
  choose(mode) {
    if (mode === "Verkopen") mode = "sell";
    if (mode === "Ontladen" && this.dischargeBlock()) return;
    if (["charge","sell","settings"].includes(mode)) return this.open(mode);
    if (mode === "Automatisch" && this.data?.active) return this.stop();
    return this.send(null, mode);
  }
  stop() {
    if (this.data?.active) return this.send({action:"stop", ...vpCommandId(this.data.id)});
  }
  async send(payload, mode) {
    if (this.busy || mode === "Verkopen") return;
    if (mode === "NOM" && (this.dialog.open || this.nomBlock !== "" ||
        vpNomBlock(this.ha.states, vpPackage(this.ha.states)) !== "")) return;
    this.busy = true;
    this.find("#submit").disabled = true;
    this.put("error", "");
    try {
      if (mode) await this.ha.callService("input_select", "select_option", {entity_id:"input_select.vp_mode", option:mode});
      else await this.ha.callService("vitapower_setup", "opdracht", payload);
      if (this.dialog.open) this.dialog.close();
    } catch (error) {
      this.put(this.dialog.open ? "notice" : "error", error?.message || "Niet gelukt. Controleer de verbinding en de installatie.");
    } finally {
      this.busy = false;
      if (this.dialog.open) this.updateDialogPreview();
    }
  }
  set hass(hass) {
    this.ha = hass;
    const id = hass.user?.id;
    const key = id ? "vitapower.shortcuts.1." + id : null;
    if (key !== this.storageKey) {
      if (this.dialog.open) this.dialog.close();
      this.storageKey = key;
      this.loadPresets();
    }
    const state = vpPanel(hass.states);
    const mode = vpCurrent(hass.states["input_select.vp_mode"]);
    const master = vpCurrent(hass.states["input_boolean.vp_control_enabled"]);
    const net = vpCurrent(hass.states["input_select.vp_netverkoop"]);
    const cooker = vpCooker(hass.states);
    const strategy = vpCurrent(hass.states["input_select.vp_strategy"]);
    const status = hass.states["sensor.vp_regelstatus"];
    const dispatch = hass.states["sensor.vp_opdrachtstatus"];
    const ack = vpCurrent(dispatch);
    const a = vpCurrent(state) ? state.attributes : null;
    // A package status change may be the only change in this HA update.
    // Refresh the labels without resetting the dialog or opening the details.
    const installed = vpPackage(hass.states);
    const nomBlock = vpNomBlock(hass.states, installed);
    this.put("package", "Pakket " + installed);
    this.put("packageVersion", installed);
    const driver = a?.driver;
    this.put("driverVersion", typeof driver === "string" && driver.startsWith("VitaPower NL ") &&
      vpVersion(driver.slice("VitaPower NL ".length)) ? driver : "Niet beschikbaar");
    const charging = a?.active && a.kind === "charge";
    const sample = vpLiveAC(hass.states["sensor.vp_battery_power"], status, charging ? a.started_ts : 0);
    const measured = sample?.w;
    const confirmed = ack && dispatch.attributes?.confirmed_w;
    const dip = a?.charge_dips?.active;
    // A positive command during start-up does not prove a physical pause.
    // Wait for the observer to see real charging first, in this very job.
    const idle = !!(charging && master === "on" && mode === "Laden" &&
      vpCurrent(hass.states["binary_sensor.vp_dispatch_confirmed"]) === "on" &&
      Number.isFinite(confirmed) && confirmed > 45 && dip?.context === "manual" &&
      dip.confirmed_w === confirmed && Number.isFinite(dip.started_ts) &&
      sample?.live && dip.started_ts >= a.started_ts && dip.started_ts <= sample.at && sample.at < a.until_ts &&
      a.actual_w === 0 && Math.abs(measured) <= 45);
    const chargeLimit = Math.min(3680, ...["vp_charge_limit_w","vp_app_charge_limit_w"]
      .map(name => Number(vpCurrent(hass.states["input_number." + name]))).filter(w => Number.isFinite(w) && w > 0));
    const zone = hass.config?.time_zone || "Europe/Amsterdam";
    if (this.stateRef === state && this.mode === mode && this.master === master &&
        this.zone === zone && this.net === net && this.cooker === cooker && this.strategy === strategy &&
        this.statusRef === status && this.dispatchRef === dispatch && this.chargeLimit === chargeLimit &&
        this.measured === measured && this.idle === idle && this.nomBlock === nomBlock) return;
    Object.assign(this, {stateRef:state, mode, master, net, cooker, strategy, zone, statusRef:status,
      dispatchRef:dispatch, chargeLimit, measured, idle, nomBlock});
    this.data = a;
    this.put("soc", vpFmt(a?.soc_pct,"%"));
    this.put("mode", mode === "Stand-by" ? "Rust" : mode || "Stand onbekend");
    const actual = vpCurrent(status);
    const watch = a?.discharge_watch, issue = vpDischargeTitle(a, master, mode, actual, confirmed);
    this.find("#dischargeNotice").hidden = !issue;
    this.put("dischargeTitle", issue);
    const request = watch?.requested_w, seconds = watch?.duration_s;
    const nearFloor = watch?.status === "near_floor";
    this.put("dischargeReading", issue ? [
      Number.isFinite(request) && request > 0 && (nearFloor ? "Laatste verzoek " : "Ontlaadverzoek ") + vpFmt(request," W",0),
      Number.isFinite(watch.measured_w) ? "Gemeten AC " + vpFmt(watch.measured_w," W",0) : "AC-meting ontbreekt",
      Number.isFinite(seconds) && seconds >= 1 && (seconds < 60 ? vpFmt(Math.floor(seconds)," s",0)
        : vpFmt(Math.floor(seconds/60)," min",0)),
    ].filter(Boolean).join(" · ") : "");
    this.put("dischargeReason", issue && nearFloor
      ? "Accu " + vpFmt(watch.soc_pct,"%") + " · Doel " + vpFmt(watch.target_pct,"%") + " · Geen nieuwe poging binnen deze marge."
      : issue && typeof watch.reason === "string" ? watch.reason : "");
    const operation = issue && actual === "Ontladen" ? "Ontladen gevraagd" : actual;
    this.put("context", [master !== "on" && "Fysieke sturing uit", operation || "Regelstatus onbekend",
      ack || "Opdrachtstatus onbekend", Number.isFinite(measured) && "Gemeten " + vpFmt(measured," W",0)]
      .filter(Boolean).join(" · "));
    const hasPeak = vpPeakFloor(a?.peak_floor_pct);
    this.find("#bar").hidden = !Number.isFinite(a?.soc_pct);
    this.find("#fill").style.width = vpPercent(a?.soc_pct);
    this.find("#minimum").hidden = !Number.isFinite(a?.minimum_pct);
    this.find("#minimum").style.left = vpPercent(a?.minimum_pct);
    this.find("#floor").hidden = !hasPeak;
    this.find("#floor").style.left = vpPercent(a?.peak_floor_pct);
    this.put("minLabel", a ? "Minimum " + vpFmt(a.minimum_pct,"%") : "");
    this.put("floorLabel", hasPeak ? "Piekgrens " + vpFmt(a.peak_floor_pct,"%") : "");
    this.put("resumeLabel", hasPeak && a.peak_resume_pct === a.peak_floor_pct + 1
      ? "Hervatten " + vpFmt(a.peak_resume_pct,"%") : "");
    const evHold = a?.ev_enabled === true && a.ev_limit_w !== null;
    const evInfo = !a?.ev_enabled ? "" : !evHold ? "Laadpaalvoorrang aan · geen laadsessie" :
      [a.ev_reason || "Wacht op de laadpaal", a.ev_limit_w > 0
        ? "Accu alleen volgens plan, maximaal " + vpFmt(a.ev_limit_w, " W", 0)
        : "Thuisaccu 0 W gevraagd"].join(" · ");
    const hold = !evHold && a?.wait_until_ts && Number.isFinite(a.predicted_pct)
      ? "tot " + createClock(zone).time.format(a.wait_until_ts * 1000) + " (verwacht " + vpFmt(a.predicted_pct,"%") + ")" : "";
    this.put("state", a ? [a.status_text, evInfo, hold, a.recovery_w > 0 && "tot " + vpFmt(a.recovery_w," W",0)].filter(Boolean).join(" · ")
      : "Tijdelijke opdrachten zijn niet beschikbaar. Controleer de installatie en de sensor VP bediening.");
    // SoC permission is not evidence that the inverter is discharging.
    const showPeak = hasPeak && !a.active && master === "on" &&
      mode === "Automatisch" && strategy === "Vooruit plannen";
    this.find("#peak").hidden = !showPeak;
    const knownPeak = showPeak && typeof a.peak_allowed === "boolean" &&
      a.peak_resume_pct === a.peak_floor_pct + 1 && typeof a.peak_reason === "string" && a.peak_reason.trim();
    this.find("#summary").setAttribute("data-peak", !knownPeak ? "" : a.peak_allowed ? "allowed" : "blocked");
    if (showPeak) this.put("peak", knownPeak ? a.peak_reason : "Status van piekopvang onbekend.");
    const shadow = a?.charge_shadow;
    const separate = vpSeparateLimit(a);
    const showShadow = master === "on" && ack && shadow?.status === "observing" &&
      Number.isFinite(shadow.confirmed_w) && shadow.confirmed_w === dispatch.attributes?.confirmed_w &&
      Number.isFinite(shadow.proposed_w) && shadow.proposed_w > 0 && shadow.proposed_w < shadow.confirmed_w &&
      Number.isFinite(shadow.target_pct) && (!separate || shadow.target_pct === a.target_pct);
    this.find("#shadowValue").hidden = !showShadow;
    this.put("shadowValue", showShadow ? (separate ? "Schaduwberekening" : "Schaduwproef tot " + vpFmt(shadow.target_pct,"%")) +
      " · " + vpFmt(shadow.proposed_w," W",0) + " berekend · geen invloed op de laadopdracht" : "");
    const last = a?.last_result;
    const finished = !a?.active && Number.isFinite(last?.finished_ts);
    const session = vpSession(a?.active ? a : finished ? last : null, zone);
    this.find("#session").hidden = !session;
    this.put("session", session);
    this.find("#result").hidden = !finished;
    const tail = last?.kind === "sell" ? last.sale_tail_status : null;
    const tailInfo = tail === "pending" ? "Teruglevering tijdens afbouw wordt nog gemeten" :
      tail === "incomplete" ? "Afbouw niet volledig gemeten" :
      tail === "complete" && Number.isFinite(last.sale_tail_kwh) && last.sale_tail_kwh >= .0005 ?
        "Inclusief circa " + vpFmt(last.sale_tail_kwh," kWh",3) + " tijdens afbouw" : "";
    if (finished) this.put("result", [
      session ? "Laatste " + (last.kind === "charge" ? "laadopdracht" : "verkoopopdracht") :
        "Vorige " + (last.kind === "charge" ? "laadbeurt" : "verkoop"),
      createClock(zone).time.format(last.finished_ts * 1000),
      last.verdict || last.reason, vpFmt(last.progress_kwh," kWh",3),
      Number.isFinite(last.amount_eur) ? vpCash(last.amount_eur) + " (schatting)" : "bedrag onbekend",
      tailInfo,
    ].filter(Boolean).join(" · "));
    const activeMode = {Laden:"charge", Verkopen:"sell"}[mode] || mode;
    const discharge = this.dischargeBlock();
    const checkNom = mode === "NOM" && nomBlock === "Installatie niet gereed";
    const modeInfo = mode === "NOM"
      ? [checkNom ? "Controleer de installatiestatus en het gemeten vermogen. NOM kan zonder laadplan doorgaan zolang de veiligheidscontroles slagen."
          : nomBlock === "" ? "De accu laadt alleen met zonneoverschot en levert bij een tekort in huis. De regeling vraagt geen netlading of verkoop."
          : nomBlock || "NOM is niet beschikbaar.", "Kies Automatisch om de planning te hervatten."].join(" ")
      : mode === "Ontladen" && !discharge && !evHold ? "De accu vult alleen het tekort in huis aan. Zonneoverschot gaat naar het net." : "";
    this.find("#modeInfo").hidden = !modeInfo;
    this.put("modeInfo", modeInfo);
    this.modes.get("NOM").hidden = nomBlock === null;
    const hints = {
      Automatisch:a?.active ? "Stop opdracht" : "Volg planning",
      charge:master !== "on" ? "Sturing uit" : "Kies W en duur",
      Ontladen:discharge || "Nul op de meter",
      NOM:checkNom ? "Gekozen · controleer de regeling" : nomBlock || (discharge ? "Minimum bereikt · laden met zonneoverschot blijft mogelijk"
        : "Laden met zonneoverschot en ontladen voor het huis"),
      "Stand-by":"Vraag 0 W",
      sell:net === "Uit" ? "Netverkoop uit" : !vpNetEnabled(net) ? "Instelling onbekend" :
        cooker === "unset" ? "Kies kooksensor" : a?.sale_block ? "Bekijk blokkade" : "Kies verkoopwijze",
      settings:!a ? "Niet beschikbaar" : vpFmt(a.minimum_pct,"%") + (hasPeak ? " · piek " + vpFmt(a.peak_floor_pct,"%") : " minimum"),
    };
    for (const [key, button] of this.modes) {
      button.setAttribute("aria-pressed", String(activeMode === key));
      button.disabled = (key === "NOM" && nomBlock !== "") ||
        (key === "Ontladen" && !!discharge) || (!a && ["charge","sell","settings"].includes(key));
      const reserved = evHold && ["charge","Ontladen","sell"].includes(key);
      if (reserved) button.disabled = true;
      this.captions.get(key).textContent = reserved ? "Laadpaalvoorrang" : hints[key];
    }
    this.find("#shortcuts").hidden = !a || evHold;
    this.find("#live").hidden = !a?.active;
    this.find("#pauseHint").hidden = !idle;
    this.put("pauseHint", idle ? "Laadopdracht nog bevestigd. De omvormer laadt nu vrijwel niet." : "");
    if (a?.active) {
      const charge = a.kind === "charge";
      this.put("title", charge ? "Laden" : "Verkopen");
      // Match the session meter's sign and idle band. Never turn a
      // discharge into charge by taking an absolute value.
      const chargingW = !sample ? null : measured < -45 ? -measured : 0;
      this.put("actual", vpFmt(charge ? chargingW : a.actual_w," W",0));
      const until = a.until_ts * 1000;
      // Before the first HA estimate, a slower browser clock can make
      // a one-minute command appear to have two minutes left.
      const span = Math.round((a.until_ts - a.started_ts) * 1000);
      const elapsedLimit = Number.isFinite(span) ? Math.max(0, span) : Infinity;
      const left = Math.max(0, Math.min(until - Date.now(), elapsedLimit)) / 60000;
      const remaining = Number.isFinite(a.eta_min) ? Math.min(a.eta_min, left) : left;
      this.put("remaining", vpFmt(Math.ceil(remaining)," min"));
      this.put("deadline", Number.isFinite(until) ? createClock(zone).time.format(until) : "—");
      const progress = this.find("progress");
      const duration = until - a.started_ts * 1000;
      if (duration > 0) progress.value = Math.max(0, Math.min(100, 100 - left * 6000000 / duration));
      else progress.removeAttribute("value");
      this.put("goal", [VP_SOURCES[a.kind]?.[a.source]?.[0],
        !charge && a.source === "solar" ? "" : (a.source === "max" ? "Maximaal" : vpFmt(a.power_w," W",0)),
        (charge || a.source !== "solar") && a.target_pct != null && "tot " + vpFmt(separate ? a.stop_pct : a.target_pct,"%"),
        a.energy_kwh && vpFmt(a.energy_kwh," kWh",2)].filter(Boolean).join(" · "));
      this.put("energyLabel", session ? "Deze opdracht" : charge ? "Geladen" : "Teruggeleverd");
      this.put("energy", vpFmt(a.progress_kwh," kWh",3));
      this.put("amountLabel", charge ? "Kosten, indicatief" : "Opbrengst, indicatief");
      this.put("amount", vpCash(a.amount_eur));
      this.put("reading", charge
        ? "Gemeten aan de AC-zijde. De kostenschatting gebruikt het deel dat uit het net kwam."
        : "Netto teruglevering gemeten via P1, inclusief zon. Opbrengst op basis van het teruglevertarief.");
    }
    if (this.dialog.open) this.updateDialogPreview();
  }
  loadPresets() {
    const box = this.find("#presets");
    box.replaceChildren();
    this.personal = [];
    if (this.storageKey) {
      try { this.personal = vpShortcuts(window.localStorage.getItem(this.storageKey)); } catch { /* privacy mode */ }
    }
    for (const [index, [name, preset]] of this.personal.entries()) {
      const row = document.createElement("div");
      row.className = "saved";
      const remove = this.button("Verwijder", () => this.writePresets(this.personal.filter((_,i) => i !== index)));
      remove.setAttribute("aria-label","Verwijder " + name);
      row.append(this.button(name, () => this.open(preset.kind, preset)), remove);
      box.append(row);
    }
    for (const [name, preset] of VP_SHORTCUTS)
      box.append(this.button(name, () => this.open(preset.kind, preset)));
  }
  writePresets(presets) {
    try {
      if (!this.storageKey) throw Error();
      window.localStorage.setItem(this.storageKey, JSON.stringify(presets));
      this.loadPresets();
      return true;
    } catch {
      this.put(this.dialog.open ? "notice" : "error", "Deze browser kan de persoonlijke snelkeuze niet opslaan.");
      return false;
    }
  }
  savePreset() {
    try {
      const name = this.find("#presetName").value.trim();
      if (!name) throw Error("Geef de snelkeuze een naam.");
      const rows = this.personal.filter(([label]) => label !== name);
      if (rows.length >= 12) throw Error("Je hebt al 12 eigen snelkeuzes. Verwijder er eerst één.");
      if (this.writePresets([[name, this.request()], ...rows])) {
        this.put("notice", "");
        this.put("saved", "Snelkeuze bewaard. Er is nog niets gestart.");
      }
    } catch (error) { this.put("notice", error.message); }
  }
  open(kind, preset) {
    const a = this.data;
    if (!a || this.busy) return;
    const f = this.fields;
    this.form.reset();
    this.kind = kind;
    this.editId = a.active ? a.id : null;
    this.put("saved", "");
    this.put("notice", "");
    const settings = kind === "settings";
    this.find("#change").hidden = !a.active || settings;
    if (a.active && !settings) this.put("change",
      "Tijd en hoeveelheid beginnen bij de nieuwe opdracht opnieuw." +
      (a.kind === kind && a.session_count ? " De sessie telt door." : ""));
    this.quantityKey = null;
    f.quantity_ok.checked = false;
    this.presetGoal = null;
    this.find("#options").hidden = settings;
    this.find("#reserve").hidden = !settings;
    for (const input of this.find("#options").querySelectorAll("select,input")) input.disabled = settings;
    for (const input of this.find("#reserve").querySelectorAll("input")) input.disabled = !settings;
    this.put("heading", settings ? "Accureserve" : kind === "charge" ? "Tijdelijk laden" : "Tijdelijk verkopen");
    this.put("submit", settings ? "Reserve opslaan" : a.active ? "Opdracht vervangen" : "Start nu");
    this.find("#submit").setAttribute("aria-describedby", settings ? "blocked" :
      (kind === "charge" ? "targetHint " : "") + "autoStop blocked quantityReason");
    if (settings) {
      this.openedReserve = vpReserve(a);
      for (const key of VP_RESERVE) f[key].value = this.openedReserve[key] ?? "";
      f.enabled.checked = this.openedReserve.enabled;
      this.find("#peakField").hidden = f.peak_floor_pct.disabled = !("peak_floor_pct" in this.openedReserve);
      f.peak_floor_pct.value = this.openedReserve.peak_floor_pct ?? "";
    } else {
      const chosen = preset || (kind === "charge"
        ? {source:"mixed", power_w:800, minutes:15}
        : {source:"surplus", power_w:0, quarter_end:true});
      this.put("method", kind === "charge" ? "Energiebron" : "Verkoopwijze");
      f.source.replaceChildren(...Object.entries(VP_SOURCES[kind]).map(([key, [label]]) => new Option(label,key)));
      f.source.value = chosen.source;
      f.override.checked = false;
      f.quarter_end.checked = chosen.quarter_end === true;
      for (const key of ["energy_kwh","minutes","end_time"]) f[key].value = chosen[key] ?? "";
      // Only the intended goal can be copied into an edit or personal shortcut.
      let goal = kind === "charge" && vpSeparateLimit(a) && (!preset || preset === a) ? a.stop_pct : chosen.target_pct;
      // Preserve older shortcuts such as 15%. Show the actual step in
      // the field and the original shortcut below it before confirmation.
      if (kind === "charge" && preset && preset !== a && goal > a.soc_pct && goal >= 10 &&
          goal !== vpStopLevel(goal) && !vpLimitChoice(vpStopLevel(goal),a).error) {
        this.presetGoal = goal;
        goal = vpStopLevel(goal);
      }
      f.target_pct.value = goal == null ? "" : kind === "charge" ? goal : Math.ceil(goal*10 - 1e-8)/10;
      this.setPower(chosen.power_w || 0);
      this.put("zone", "Tijdzone " + this.zone + ". Een verstreken eindtijd geldt voor morgen.");
    }
    this.updateDialogPreview();
    this.dialog.showModal();
    this.dialog.scrollTop = 0;
  }
  setPower(watts) {
    const f = this.fields;
    const options = [250,500,800,1000,1500,2000,2500,3000];
    f.watts.replaceChildren(new Option("Maximaal","0"),
      ...options.map(n => new Option(vpFmt(n," W",0),String(n))), new Option("Eigen vermogen","custom"));
    f.watts.value = options.includes(watts) || !watts ? String(watts) : "custom";
    f.power_w.value = watts || "";
  }
  limitChoice() {
    return this.kind === "charge" ? vpLimitChoice(this.fields.target_pct.value,this.data) : null;
  }
  canChooseNoCooker() {
    const states = this.ha.states, panel = vpPanel(states);
    const a = vpCurrent(panel) && panel.attributes;
    return this.kind === "sell" && this.editId === null && a?.active === false &&
      typeof a.sale_block === "string" && typeof a.sale_solar_block === "string" &&
      vpCurrent(states["input_select.vp_netverkoop"]) === "Alleen met knop" &&
      vpCurrent(states["input_select.vp_mode"]) === "Automatisch" &&
      vpCurrent(states["binary_sensor.vp_netverkoop_vrijgegeven"]) === "off" &&
      vpCooker(states) === "unset";
  }
  async confirmNoCooker() {
    if (this.busy || !this.dialog.open || !this.canChooseNoCooker()) return;
    this.busy = true;
    this.put("notice", "");
    this.put("saved", "");
    this.updateDialogPreview();
    try {
      await this.ha.callService("input_text","set_value",{entity_id:VP_COOKER,value:""});
      this.put("saved", "Keuze verstuurd. Controleer de verkoopinstellingen en druk zelf op Start nu.");
    } catch (error) {
      this.put("notice", error?.message || "Opslaan mislukt. Controleer je rechten en de verbinding.");
    } finally {
      this.busy = false;
      if (this.dialog.open) this.updateDialogPreview();
    }
  }
  blockReason(choice) {
    const a = this.data, f = this.fields;
    if (!a) return "Bediening tijdelijk niet beschikbaar.";
    if (this.kind === "settings") return a.active ? "Stop eerst de actieve opdracht om je reserve te wijzigen." : "";
    if (a.ev_enabled === true && a.ev_limit_w !== null) return "Laadpaalvoorrang actief. Wacht op het einde van de laadsessie en geldige metingen.";
    if ((a.active ? a.id : null) !== this.editId) return "De actieve opdracht is gewijzigd. Open de bediening opnieuw.";
    if (this.master !== "on") return "De fysieke sturing staat uit.";
    if (!Number.isFinite(a.soc_pct)) return "Wacht op een actuele acculading.";
    const target = f.target_pct.value === "" ? null : Number(f.target_pct.value);
    if (this.kind === "charge") {
      if (a.soc_pct >= 100) return "De accu is al vol.";
      return choice?.error || "";
    }
    if (!vpNetEnabled(this.net)) return this.net === "Uit"
      ? "Netverkoop staat uit. Controleer de instelling en je teruglevertarief bij Prijsbron en regeling."
      : "De instelling voor netverkoop is onbekend.";
    const source = f.source.value;
    const block = source === "solar" ? a.sale_solar_block : a.sale_block;
    if (typeof block !== "string") return "De verkoopcontrole ontbreekt. Controleer de pakketversie.";
    if (this.cooker === "missing") return "Kooksensorinstelling tijdelijk niet beschikbaar.";
    if (this.cooker === "offline") return "De gekoppelde kooksensor is niet bereikbaar. Controleer de sensor.";
    if (this.cooker === "unset" && !this.canChooseNoCooker())
      return "Koppel een kooksensor bij Prijsbron en regeling. Zonder sensor kies je eerst Automatisch en Alleen met knop, zonder actieve opdracht.";
    if (block) return block;
    if (this.cooker === "unset") return "Bevestig eerst je keuze voor de kooksensor.";
    if (this.cooker === "on") return "Wacht tot de kooksensor vijf minuten uit is.";
    if (source === "solar") return "";
    if (this.strategy !== "Vooruit plannen") return "Kies eerst Vooruit plannen als planningsstrategie.";
    if (this.dischargeBlock()) return this.dischargeBlock() + ". De accu kan nu niet aan het net leveren.";
    if (source === "surplus" && a.sale_ok !== true) return "Er is nu geen rendabel accuoverschot beschikbaar.";
    if (target != null && (vpStopLevel(target) >= a.soc_pct || (source !== "surplus" && target < a.minimum_pct)))
      return "Kies een verkoopgrens vanaf het minimum en onder de huidige acculading.";
    return "";
  }
  // Home Assistant assigns a boolean to card.preview, including on the live dashboard.
  updateDialogPreview() {
    const f = this.fields, a = this.data;
    const choice = this.limitChoice();
    const block = this.blockReason(choice);
    this.find("#cookerChoice").hidden = !this.canChooseNoCooker();
    this.find("#noCooker").disabled = this.busy;
    const choices = choice?.choices && block === choice.error ? choice.choices : [];
    const options = this.find("#targetOptions");
    options.hidden = !choices.length;
    if (this.choicesKey !== choices.join()) {
      this.choicesKey = choices.join();
      options.replaceChildren(...choices.map(value => this.button("Kies " + vpFmt(value,"%"), () => {
        f.target_pct.value = String(value);
        this.fieldChanged(f.target_pct);
        f.target_pct.focus?.();
      })));
    }
    if (block) f.override.checked = false;
    this.put("blocked", block);
    this.find("#submit").disabled = this.busy || !!block;
    this.find("#autoStop").hidden = this.kind === "settings" || !!block;
    this.displayedLimit = !block ? choice?.limit : undefined;
    this.put("autoStop", this.displayedLimit != null
      ? "Stopt vanzelf bij " + vpFmt(choice.stop,"%") + " of de eerste andere grens. Door de extra meetstap kan de accu 0,4 procentpunt hoger eindigen."
      : "Stopt vanzelf zodra het eerste doel is bereikt.");
    const notes = [];
    const near = !block && choice && !choice.limit && choice.stop - a.soc_pct <= .400001;
    if (!block && choice) {
      if (this.presetGoal != null) notes.push("Je snelkeuze van " + vpFmt(this.presetGoal,"%") +
        " valt tussen twee meetstappen. Het laaddoel wordt " + vpFmt(choice.stop,"%") + ".");
      if (!choice.limit) notes.push(near
        ? "Je zit binnen één meetstap (0,4 procentpunt) van het laaddoel. De omvormer kan al stoppen of niet beginnen met laden."
        : "De omvormer kan één meetstap (0,4 procentpunt) eerder stoppen.");
    }
    const hint = this.find("#targetHint");
    hint.hidden = !notes.length;
    hint.setAttribute("data-near", String(!!near));
    this.put("targetHint", notes.join(" "));
    if (!a || this.kind === "settings") this.checkQuantity(null);
    if (!a) return;
    if (this.kind === "settings") {
      const low = Number(f.minimum_pct.value);
      const at = low - Number(f.margin_pct.value);
      const peak = Number(f.peak_floor_pct.value);
      this.find("#peakPolicy").hidden = f.peak_floor_pct.disabled;
      this.put("peakPolicy", vpPeakFloor(peak)
        ? "Bij " + peak + "% of lager stopt de opvang van onverwachte huispieken. Dit kan weer vanaf " +
          (peak + 1) + "%. Gepland ontladen volgt het gewone minimum. Een hogere ontlaadgrens gaat altijd voor."
        : "Kies een hele piekgrens van 10 t/m 95%.");
      this.put("policy", f.enabled.checked
        ? "Bij " + vpFmt(Math.max(10,at),"%") + " of lager aanvullen tot circa " + vpFmt(low,"%") + ". Een hogere installatiegrens gaat voor."
        : "De ontlaadgrens blijft gelden. Automatisch bijladen voor de reserve staat uit.");
      return;
    }
    const sell = this.kind === "sell", source = f.source.value;
    const solarSale = sell && source === "solar";
    const fixed = source === "fixed";
    const hidden = solarSale || source === "max";
    this.find("#limit").hidden = hidden;
    this.find("#goalField").hidden = f.target_pct.disabled = solarSale;
    f.watts.options[0].disabled = fixed;
    if (fixed && f.watts.value === "0") f.watts.value = "1000";
    this.find("#ownLimit").hidden = f.power_w.disabled = hidden || f.watts.value !== "custom";
    f.power_w.required = !f.power_w.disabled;
    this.put("sourceHint", VP_SOURCES[this.kind][source][1]);
    this.put("powerLabel", sell ? "Naar het net" : source === "grid" ? "Netbijdrage" : "Laadvermogen");
    this.put("now", "Accu " + vpFmt(a.soc_pct,"%") + " · Minimum " + vpFmt(a.minimum_pct,"%") + " · " + vpPrice(sell ? a.sale_price : a.buy_price));
    const consent = vpForcedSale(this.kind, source);
    this.find("#consent").hidden = !consent;
    this.put("economy", (a.sale_ok ? "Er is nu een verkoopkans." : "Er is nu geen bevestigde rendabele verkoopkans.") +
      " Je kunt de avondreserve aanspreken. Later terugkopen kan meer kosten dan de verkoop opbrengt. Je minimum blijft gelden.");
    let note = "Na afloop hervat de automatische planning.";
    if (!sell && source !== "grid") {
      const chosen = Number(f.watts.value === "custom" ? f.power_w.value : f.watts.value);
      const watts = f.watts.value === "0" ? this.chargeLimit : Math.min(this.chargeLimit,chosen);
      const minutes = Number(f.minutes.value);
      if (watts > 0 && watts <= 3680 && minutes > 0 && minutes <= 1440) {
        const amount = vpFmt(watts * minutes / 60000," kWh",3);
        note = "Bij " + vpFmt(watts," W",0) + " in " + minutes + " min circa " + amount +
          ". Een eerder bereikt doel of minder beschikbaar vermogen verlaagt dit.";
      }
    } else if (sell && !solarSale) {
      const available = a.sale_available_kwh;
      const estimate = Number.isFinite(available) && Number.isFinite(a.sale_price)
        ? vpCash(available * a.sale_price) : "onbekend";
      note = "Berekend accuoverschot " + vpFmt(available," kWh",2) + ". Indicatieve opbrengst van dat overschot bij het huidige tarief " + estimate + ".";
      const floor = source === "surplus" ? a.sale_floor_pct : a.minimum_pct;
      if (Number.isFinite(floor)) {
        const limit = Math.max(floor, Number(f.target_pct.value) || 0);
        note += " Stopgrens " + vpFmt(vpStopLevel(limit),"%") + ".";
      }
    }
    this.put("preview", note);
    let request = null;
    if (!block && f.energy_kwh.value) {
      try { request = this.request(); } catch { /* Incomplete values are checked on submit. */ }
    }
    this.checkQuantity(request);
  }
  checkQuantity(request) {
    const warning = request ? vpQuantity(request,this.data,this.zone,this.chargeLimit) : "";
    const key = warning ? JSON.stringify([request,this.chargeLimit,this.data.capacity_kwh,this.zone]) : null;
    const field = this.fields.quantity_ok;
    if (!key || key !== this.quantityKey) field.checked = false;
    this.quantityKey = key;
    this.find("#quantityWarning").hidden = !warning;
    this.put("quantityReason", warning);
    if (warning && !field.checked) {
      this.put("blocked", "Controleer en bevestig de hoeveelheid of pas deze aan.");
      this.find("#autoStop").hidden = true;
      this.find("#submit").disabled = true;
      return false;
    }
    return true;
  }
  request() {
    const f = this.fields;
    return vpRequest(this.kind, {
      source:f.source.value, power_w:f.watts.value === "custom" ? (f.power_w.disabled ? 0 : f.power_w.value) : f.watts.value,
      quarter_end:f.quarter_end.checked, target_pct:f.target_pct.value,
      energy_kwh:f.energy_kwh.value, minutes:f.minutes.value, end_time:f.end_time.value,
    });
  }
  submit() {
    if (this.busy || !this.dialog.open || !this.form.reportValidity()) return;
    try {
      const a = this.data, f = this.fields;
      const choice = this.limitChoice();
      const block = this.blockReason(choice);
      if (block) throw Error(block);
      if (choice?.limit !== this.displayedLimit) {
        this.updateDialogPreview();
        throw Error("Controleer je laaddoel voordat je bevestigt.");
      }
      if (this.kind === "settings") {
        if (JSON.stringify(vpReserve(a)) !== JSON.stringify(this.openedReserve))
          throw Error("De instellingen zijn intussen gewijzigd. Open Reserve opnieuw.");
        const settings = Object.fromEntries(VP_RESERVE.map(key => [key,Number(f[key].value)]));
        if (!f.peak_floor_pct.disabled) {
          settings.peak_floor_pct = Number(f.peak_floor_pct.value);
          if (!vpPeakFloor(settings.peak_floor_pct)) throw Error("Kies een heel percentage van 10 t/m 95 voor piekopvang.");
        }
        return this.send({action:"settings", enabled:f.enabled.checked, ...settings});
      }
      const request = this.request();
      if (!this.checkQuantity(request)) {
        this.find("#quantityWarning").scrollIntoView?.({block:"center"});
        return;
      }
      if (vpForcedSale(this.kind, request.source)) {
        if (!f.override.checked) {
          f.override.focus?.({preventScroll:true});
          this.find("#consent").scrollIntoView?.({block:"center"});
          throw Error("Bevestig het financiële risico of kies alleen het accuoverschot.");
        }
        request.override = true;
      }
      // Transform only the outgoing command, after validating the user's
      // own goal for the energy estimate, and never a saved shortcut.
      if (choice?.limit) {
        request.stop_pct = choice.stop;
        request.target_pct = choice.limit;
      }
      return this.send({action:"start", ...request, ...vpCommandId(this.editId)});
    } catch (error) { this.put("notice", error.message); }
  }
}

if (!customElements.get("vitapower-bediening")) {
  customElements.define("vitapower-bediening", VitaPowerBediening);
}
