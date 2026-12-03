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

class VitaPowerPlanCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { display: block; padding: 18px 16px; color: var(--primary-text-color); }
        header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .65rem; }
        h2 { margin: 0; font: 500 1.22rem var(--paper-font-body1_-_font-family, sans-serif); }
        .days { display: flex; gap: 3px; }
        button { background: transparent; color: inherit; border: 1px solid var(--divider-color, #8892);
          border-radius: 18px; min-height: 32px; padding: 4px 10px; cursor: pointer; font: inherit; }
        button[aria-pressed=true] { background: var(--primary-color, #0788c0); color: var(--text-primary-color, white); }
        canvas { width: 100%; height: 185px; display: block; cursor: crosshair; touch-action: pan-y; }
        .meta, .detail, .legend { font-size: .89rem; line-height: 1.45; }
        .meta { color: var(--secondary-text-color); margin: 9px 0 0; }
        .legend { display: flex; flex-wrap: wrap; gap: 4px 1.1rem; margin-bottom: 2px; }
        .legend span { display: inline-flex; align-items: center; gap: 5px; }
        i { border-radius: 2px; width: 13px; height: 7px; }
        .charge { background: #31ae69; } .discharge { background: #f1b62f; }
        .price { background: #42a4dc; height: 3px; }
        .detail { margin: 4px 0 0; min-height: 2.5em; font-variant-numeric: tabular-nums; }
        input { width: 100%; margin: 4px 0; accent-color: var(--primary-color); }
      </style>
      <ha-card>
        <header>
          <h2>Stroomprijs en accuplanning</h2>
          <div class="days"><button type="button" aria-pressed="true">Vandaag</button>
          <button type="button" aria-pressed="false">Morgen</button></div>
        </header>
        <p class="meta"></p>
        <canvas role="img" aria-label="Kwartierprijzen met de laad- en ontlaadplanning eronder"></canvas>
        <div class="legend">
          <span><i class="price"></i>Inkoopprijs</span><span><i class="charge"></i>Laden</span>
          <span><i class="discharge"></i>Ontladen</span>
        </div>
        <input type="range" min="0" step="1" aria-label="Kies een kwartier">
        <p class="detail" aria-live="polite"></p>
      </ha-card>`;
    this.$ = (selector) => this.shadowRoot.querySelector(selector);
    this.dayOffset = 0;
    this.selected = null;
    this.zone = "";
    this.dayKey = "";
    this.now = Date.now();
    this.shadowRoot.querySelectorAll("button").forEach((button, index) => {
      button.onclick = () => {
        this.dayOffset = index;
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
    if (this.zone === zone && this.priceEntity === prices && this.planEntity === plan &&
        this.provider === provider && this.session === session) return;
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
    const key = new Date(Date.parse(today + "T00:00:00Z") + this.dayOffset * DAY).toISOString().slice(0, 10);
    if (this.dayKey !== key) {
      this.dayKey = key;
      this.starts = this.clock.quarters(key);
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
    const source = this.priceEntity?.attributes || {};
    if (source.source) statuses.push(source.source);
    if (source.status && source.status !== "ok") statuses.push(source.status);
    else if (!pricesExist) statuses.push("Nog geen prijzen voor deze dag");
    if (ready && !sameSource) statuses.push("Wachten op een plan voor deze prijsbron");
    else if (!currentPlan) statuses.push(ready ? "Wachten op een vers kwartierplan" : (attributes.reason || "Nog geen geldig plan"));
    else if (!planExists) statuses.push("Nog geen plan voor deze dag");
    else if (Number.isFinite(generatedAt)) statuses.push("Plan berekend om " + this.clock.time.format(generatedAt));
    this.$(".meta").textContent = statuses.join(" · ");
    this.shadowRoot.querySelectorAll("button").forEach((button, i) => {
      button.setAttribute("aria-pressed", String(this.dayOffset === i));
    });
    const price = this.prices.get(this.starts[index]);
    const slot = currentPlan && this.plan.get(this.starts[index]);
    const begin = this.clock.time.format(this.starts[index]);
    const end = this.clock.time.format(this.starts[index] + QUARTER);
    const repeated = (this.starts.length > 96 && this.starts.some((t, i) => i !== index && this.clock.time.format(t) === begin));
    const zoneLabel = repeated ? " (" + new Intl.DateTimeFormat("nl-NL", {
      timeZone: this.zone, timeZoneName: "shortOffset",
    }).formatToParts(this.starts[index]).find((part) => part.type === "timeZoneName").value + ")" : "";
    const detail = [begin + "–" + end + zoneLabel, price ? "€ " + EURO.format(price.price) + "/kWh" : "prijs ontbreekt"];
    if (slot) {
      const bands = { low: "lage band", middle: "middenband", high: "hoge band" };
      const action = slot.power_w > 0 ? "laden" : "ontladen";
      detail.push(slot.power_w ? WATTS.format(Math.abs(slot.power_w)) + " W " + action + " gepland" : "0 W gepland");
      if (bands[slot.band]) detail.push(bands[slot.band]);
      if (slot.lookahead) {
        if (slot.sale && slot.power_w <= 0) {
          detail.push("verkoopgrens " + Math.ceil(slot.sale.floor_pct) + "% SOC",
            slot.sale.automatic ? "gunstig verkoopkwartier" : "later gunstiger verkoopkwartier");
        } else detail.push("geen verkoopruimte gepland");
      }
    } else detail.push("geen actueel plan voor dit kwartier");
    const summary = detail.join(" · ");
    this.$(".detail").textContent = summary;
    const range = this.$("input");
    range.max = this.starts.length - 1;
    range.value = index;
    range.setAttribute("aria-valuetext", summary);
    this.draw(index, currentPlan);
  }

  draw(index, currentPlan) {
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
    // Price curve is broken over missing quarters. The bar below each quarter shows the plan's sign.
    ctx.lineWidth = 2.4;
    ctx.strokeStyle = "#42a4dc";
    ctx.beginPath();
    let previous = false;
    for (let i = 0; i < count; i++) {
      const price = this.prices.get(this.starts[i]);
      if (price) {
        if (previous) ctx.lineTo(x(i), y(price.price));
        else ctx.moveTo(x(i), y(price.price));
        ctx.lineTo(x(i + 1), y(price.price));
      }
      previous = Boolean(price);
      const slot = currentPlan && this.plan.get(this.starts[i]);
      if (slot && slot.power_w !== 0) {
        ctx.fillStyle = slot.power_w > 0 ? "#31ae69" : "#f1b62f";
        ctx.fillRect(x(i), bottom + 7, x(i + 1) - x(i) + .1, 7);
      }
    }
    ctx.stroke();
    ctx.fillStyle = dim;
    for (let i = 0; i < count; i += 1) {
      const time = this.clock.time.format(this.starts[i]);
      if (["00:00", "06:00", "12:00", "18:00"].includes(time)) {
        ctx.textAlign = i === 0 ? "left" : "center";
        ctx.fillText(time, x(i), height - 5);
      }
    }
    ctx.textAlign = "right"; ctx.fillText("24:00", right, height - 5);
    ctx.fillStyle = dim;
    ctx.fillRect(x(index + .5), top, 1, bottom - top + 15);
  }
}

if (!customElements.get("vitapower-plan-card")) {
  customElements.define("vitapower-plan-card", VitaPowerPlanCard);
}
