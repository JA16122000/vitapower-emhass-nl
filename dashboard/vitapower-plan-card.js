// Local Home Assistant Lovelace card. All measurements and schedules stay in the browser.
const QUARTER = 15 * 60 * 1000;
const DAY = 24 * 60 * 60 * 1000;
const EURO = new Intl.NumberFormat("nl-NL", {
  minimumFractionDigits: 3, maximumFractionDigits: 4,
});
const WATTS = new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 });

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
  return boot <= solved && quarter <= solved && solved <= generated && generated <= now &&
    Date.parse(a.valid_until) === quarter + QUARTER &&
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

class VitaPowerPlanCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { display: block; padding: 16px; color: var(--primary-text-color);
          background: linear-gradient(145deg,rgba(37,99,91,.10),transparent 72%),var(--ha-card-background,var(--card-background-color));
          border-radius: var(--ha-card-border-radius,16px); }
        .current { margin: 12px 0 4px; font-variant-numeric: tabular-nums; }
        .current strong { font-size: 1.65rem; margin-inline-end: 5px; }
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
        <canvas role="img" aria-label="Kwartierprijzen, huishoudplan en apart de verkoopkansen"></canvas>
        <div class="legend">
          <span><i class="price"></i>Inkoopprijs</span><span><i class="charge"></i>Laden</span>
          <span><i class="discharge"></i>Ontladen</span><span><i class="idle"></i>Rust</span>
          <span><i class="offer"></i>Verkoopkans</span><span><i class="sale"></i>Verkopen (vrijgegeven)</span>
        </div>
        <p class="export"></p>
        <input type="range" min="0" step="1" aria-label="Kies een kwartier">
        <p class="detail" aria-live="polite"></p>
      </ha-card>`;
    this.$ = (selector) => this.shadowRoot.querySelector(selector);
    this.dayMode = 0;
    this.selected = null;
    this.zone = "";
    this.dayKey = "";
    this.now = Date.now();
    this.shadowRoot.querySelectorAll("button").forEach((button, index) => {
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
  }

  setConfig(config) {
    this.config = { prices: "sensor.vp_prices", plan: "sensor.vp_plan", ...config };
    if (this.state) this.hass = this.state;
  }

  getCardSize() { return 6; }

  connectedCallback() {
    this.resize = new ResizeObserver(() => this.render());
    this.resize.observe(this.$("canvas"));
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
  }

  set hass(hass) {
    this.state = hass;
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
    this.extra = extra;
    this.policy = status[0];
    this.lookahead = status[1] === "Vooruit plannen";
    this.armed = status[2] === "on";
    this.granted = status[3] === "on" && this.armed && ["Alleen met knop","Automatisch na koken"].includes(this.policy);
    this.soc = status[4].trim() ? Number(status[4]) : NaN;
    this.provider = provider;
    this.session = session;
    if (this.zone !== zone) {
      this.zone = zone;
      this.clock = createClock(zone);
      this.dayKey = "";
    }
    this.priceEntity = prices;
    this.planEntity = plan;
    this.prices = slotsOf(prices, "price");
    this.plan = slotsOf(plan, "power_w");
    this.render();
  }

  select(index) {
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
    }
    if (!this.starts.length) return;
    const current = this.starts.indexOf(Math.floor(this.now / QUARTER) * QUARTER);
    const index = this.selected ?? Math.max(0, current);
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
    this.$(".current strong").textContent = priceNow && source.status === "ok" ? "€ " + EURO.format(priceNow.price) : "—";
    this.$(".current span").textContent = " /kWh · huidig kwartier";
    if (source.source) statuses.push(source.source);
    if (source.status && source.status !== "ok") statuses.push(source.status);
    else if (!pricesExist) statuses.push("Nog geen prijzen voor deze dag");
    if (ready && !sameSource) statuses.push("Wachten op een plan voor deze prijsbron");
    else if (!currentPlan) statuses.push(ready ? "Wachten op een vers kwartierplan" : (attributes.reason || "Nog geen geldig plan"));
    else if (!planExists) statuses.push("Nog geen plan voor deze dag");
    else if (Number.isFinite(generatedAt)) statuses.push("Plan berekend om " + this.clock.time.format(generatedAt));
    this.$(".meta").textContent = statuses.join(" · ");
    this.shadowRoot.querySelectorAll("button").forEach((button, i) => {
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
      if (bands[slot.band]) detail.push(bands[slot.band]);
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
    this.draw(index, currentPlan, canSell);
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

if (!customElements.get("vitapower-plan-card")) {
  customElements.define("vitapower-plan-card", VitaPowerPlanCard);
}
