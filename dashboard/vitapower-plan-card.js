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


const APEX_REPOSITORY_ID = "331701152";
const APEX_PATH = "/local/community/apexcharts-card/apexcharts-card.js";
let apexLoading;

// The wizard provisions the resource. A full YAML install can also be opened before running the wizard.
async function loadApexResource(hass) {
  if (customElements.get("apexcharts-card")) return;
  let resources;
  try { resources = await hass.callWS({type:"lovelace/resources"}); } catch { resources = []; }
  const existing = (resources || []).find(r => {
    const url = new URL(r.url, location.origin);
    return url.origin === location.origin && [APEX_PATH,"/hacsfiles/apexcharts-card/apexcharts-card.js"].includes(url.pathname);
  });
  if (customElements.get("apexcharts-card")) return;
  if (existing) { await import(existing.url); return; }
  if (!hass.user?.is_admin) { await import(APEX_PATH); return; }
  const info = await hass.callWS({type:"marketplace/repository/info",repository_id:APEX_REPOSITORY_ID});
  if (info.full_name?.toLowerCase() !== "romrider/apexcharts-card") throw Error("ApexCharts ontbreekt in de catalogus");
  if (!info.installed) {
    await hass.callWS({type:"marketplace/repository/install",repository:APEX_REPOSITORY_ID});
    // Marketplace registered its versioned URL on storage dashboards. Reuse that exact module URL.
    try { resources = await hass.callWS({type:"lovelace/resources"}); } catch { resources = []; }
    const saved = (resources || []).find(r => {
      const url = new URL(r.url,location.origin);
      return url.origin === location.origin && url.pathname === APEX_PATH;
    });
    if (saved) { await import(saved.url); return; }
  }
  if (!customElements.get("apexcharts-card")) await import(APEX_PATH);
}

function ensureApex(hass) {
  if (!apexLoading) {
    apexLoading = loadApexResource(hass).finally(() => { apexLoading = null; });
  }
  return apexLoading;
}

// Matched to the price bands on the Home dashboard (EUR/kWh).
const PRICE_BANDS = [[0.20, "#36CF83"], [0.27, "#9AD65B"], [0.34, "#F2D35C"],
  [0.41, "#F49A4E"], [0.48, "#EC5B64"]];

function mountHover(chart, owner) {
  const root = chart.el;
  if (!root) return;
  if (root.vpHoverBox) {
    if (!root.contains(root.vpHoverBox)) root.appendChild(root.vpHoverBox);
    root.vpDrawSelection();
    return root.vpDrawSelection;
  }

  root.style.position = 'relative';
  const box = document.createElement('div');
  box.setAttribute('role','tooltip');
  box.style.cssText = 'display:none;position:absolute;z-index:12;pointer-events:none;white-space:pre-line;max-width:calc(100% - 12px);padding:8px 11px;border:1px solid var(--divider-color,#555);border-radius:7px;background:var(--card-background-color,#222);color:var(--primary-text-color,#fff);font:13px/1.55 var(--primary-font-family,sans-serif);box-shadow:0 2px 8px #0004;';
  const cursorLine = document.createElement('div');
  cursorLine.setAttribute('aria-hidden','true');
  cursorLine.style.cssText = 'display:none;position:absolute;width:0;z-index:11;pointer-events:none;border-left:1px dashed var(--primary-text-color,#ddd);opacity:.60;';
  root.vpHoverBox=box;
  root.appendChild(box);
  const clock = new Intl.DateTimeFormat('nl-NL',{timeZone:owner.zone,hour:'2-digit',minute:'2-digit'});
  const date = new Intl.DateTimeFormat('nl-NL',{timeZone:owner.zone,day:'2-digit',month:'2-digit'});
  let pointer, history=[], historyFrom=Infinity, historyTo=-Infinity, pending=false, retry=0;
  function placeLine(x, grid, bounds) {
    if (!root.contains(cursorLine)) root.appendChild(cursorLine);
    cursorLine.style.left=x+'px';
    cursorLine.style.top=(grid.top-bounds.top)+'px';
    cursorLine.style.height=grid.height+'px';
    cursorLine.style.display='block';
  }
  function drawSelection() {
    if (pointer) return;
    const grid = root.querySelector('.apexcharts-grid')?.getBoundingClientRect();
    const {minX, maxX} = chart.w.globals;
    const t = owner.selected == null ? NaN : owner.starts[owner.selected] + QUARTER / 2;
    if (!grid?.width || !(maxX > minX && t >= minX && t < maxX)) {
      cursorLine.style.display='none';
      return;
    }
    const bounds = root.getBoundingClientRect();
    placeLine(grid.left - bounds.left + grid.width * (t - minX) / (maxX - minX), grid, bounds);
  }
  function hide() { pointer=null; box.style.display='none'; drawSelection(); }
  function draw() {
    if (!pointer) return;
    if (!root.contains(box)) root.appendChild(box);
    const grid=root.querySelector('.apexcharts-grid')?.getBoundingClientRect();
    if (!grid || grid.width<=0 || pointer.x<grid.left || pointer.x>grid.right || pointer.y<grid.top || pointer.y>grid.bottom) return hide();
    const g=chart.w.globals, from=g.minX, to=g.maxX;
    if (!Number.isFinite(from)||!(to>from)) return hide();
    const t=Math.min(to-1,from+(to-from)*(pointer.x-grid.left)/grid.width);
    const hass=owner.state;
    if (!hass) return hide();
    const states=hass.states, now=Date.now();
    const quarter=Math.floor(t/QUARTER)*QUARTER;
    const price=owner.prices.get(quarter)?.price;
    const valid=planForQuarter(owner.planEntity,owner.priceEntity,owner.provider,owner.session,now);
    const q=valid && owner.plan.get(quarter);
    const formatter=(v,d)=>v.toLocaleString('nl-NL',{minimumFractionDigits:d,maximumFractionDigits:d});
    let label=t<now?'Acculading gemeten':'Acculading verwacht', soc=null;
    if (t<now) {
      const expired=t<historyFrom || (t>historyTo && now-historyTo>60000);
      if (expired && !pending && now>retry) {
        pending=true;
        const begin=Math.min(from,t)-900000;
        hass.callApi('GET','history/period/'+encodeURIComponent(new Date(begin).toISOString())+'?filter_entity_id=sensor.vp_soc&end_time='+encodeURIComponent(new Date(now).toISOString())+'&minimal_response&no_attributes').then(data=>{
          history=(data[0]||[]).map(s=>[Date.parse(s.last_changed||s.last_updated),s.state==null||s.state===''?NaN:Number(s.state)]);
          historyFrom=begin; historyTo=now;
        }).catch(()=>{retry=Date.now()+60000;}).finally(()=>{pending=false;if(root.isConnected)draw();});
      }
      for(let i=history.length-1;i>=0;i--) if(history[i][0]<=t) {soc=history[i][1];break;}
    } else if(q && Number.isFinite(q.soc_end_pct)) {
      const previous=owner.plan.get(quarter-QUARTER), begin=Date.parse(q.start), finish=Date.parse(q.end);
      const current=begin<=now && now<finish;
      const startSoc=current?parseFloat(states['sensor.vp_soc']?.state):(previous?.end===q.start?previous.soc_end_pct:null);
      if(Number.isFinite(startSoc)) {
        const anchor=current?now:begin;
        soc=startSoc+(q.soc_end_pct-startSoc)*(t-anchor)/(finish-anchor);
      } else {soc=q.soc_end_pct;label+=' om '+clock.format(finish);}
    }
    box.textContent=date.format(t)+' · '+clock.format(t)+'\nStroomprijs   '+(Number.isFinite(price)?'€ '+formatter(price,4)+'/kWh':'—')+'\n'+label+'   '+(Number.isFinite(soc)?formatter(soc,1)+'%':pending?'laden…':'—');
    box.style.display='block';
    const bounds=root.getBoundingClientRect(), x=pointer.x-bounds.left,y=pointer.y-bounds.top;
    placeLine(x, grid, bounds);
    box.style.left=Math.max(3,Math.min(bounds.width-box.offsetWidth-3,x+14+box.offsetWidth>bounds.width?x-box.offsetWidth-14:x+14))+'px';
    box.style.top=Math.max(3,Math.min(bounds.height-box.offsetHeight-3,y-box.offsetHeight-8))+'px';
  }
  const move=e=>{pointer={x:e.clientX,y:e.clientY};draw();};
  root.addEventListener('pointermove',move,{passive:true});
  root.addEventListener('pointerdown',move,{passive:true});
  root.addEventListener('pointerleave',hide);
  root.addEventListener('pointercancel',hide);
  root.vpDrawSelection = drawSelection;
  drawSelection();
  return drawSelection;
}

function apexPlanConfig(entity, duration, offset, title) {
  const price = (type, width, opacity) => ({
    entity, name: "Huidig kwartier", type, color: "#46C7B2", yaxis_id: "prijs",
    attribute: "vp_current_price", unit: "€/kWh", float_precision: 4,
    curve: "smooth", stroke_width: width, extend_to: false,
    show: {in_header: type === "line" ? "raw" : false, legend_value: false, header_color_threshold: true},
    color_threshold: PRICE_BANDS.map(([value, color]) => ({value, color, opacity})),
    data_generator: "return entity.attributes.vp_chart.price;",
  });
  const strip = (key, name, color, width) => ({
    entity, name, color, type: "line", yaxis_id: "plan", curve: "straight",
    stroke_width: width, extend_to: false, show: {in_header:false, legend_value:false},
    data_generator: "return entity.attributes.vp_chart." + key + ";",
  });
  return {
    type: "custom:apexcharts-card", graph_span: duration + "min",
    span: offset ? {start:"day", offset:"+" + offset + "min"} : {start:"day"},
    cache: false, update_delay: "0s",
    header: {show:true, title, show_states:true, colorize_states:true},
    now: {show:true, label:"Nu", color:"#A6B4BC"}, experimental: {color_threshold:true},
    series: [price("area",0,.22), price("line",2.5,1),
      strip("idle","Rust","#657883",3), strip("charge","Laden","#36CF83",7),
      strip("discharge","Ontladen","#F4CF48",7), strip("offer","Verkoopkans","#B18ADE",3),
      strip("sale","Verkoop vrijgegeven","#B45FFF",7),
      {...strip("soc","Verwachte acculading","#93B8CC",1.75), yaxis_id:"soc",
        curve:"smooth", unit:"%", float_precision:1}],
    yaxis: [
      {id:"prijs",min:"~0",decimals:2,apex_config:{tickAmount:4,forceNiceScale:true,
        labels:{style:{fontSize:"10px",colors:["#9EAEB6"]},
          formatter:"EVAL:function(v){ return '€ ' + Number(v).toFixed(2).replace('.', ','); }"}}},
      {"id":"soc","min":0,"max":100,"opposite":true,"decimals":0,"apex_config":{"tickAmount":4,"labels":{"style":{"colors":["#89ABBE"],"fontSize":"10px"},"formatter":"EVAL:function(v){return Math.round(v)+'%';}"}}},
      {id:"plan",min:0,max:100,show:false,decimals:0,apex_config:{forceNiceScale:false}},
    ],
    apex_config: {
      stroke:{dashArray:[0,0,0,0,0,3,0,4]},
      chart:{events:{mounted:"EVAL:function(c){c.el.getRootNode().host?.vpMountHover?.(c);}",
        updated:"EVAL:function(c){c.el.getRootNode().host?.vpMountHover?.(c);}"},height:285,fontFamily:"inherit",toolbar:{show:false},zoom:{enabled:false},animations:{enabled:false}},
      legend:{show:false}, markers:{size:0,hover:{size:4}},
      grid:{borderColor:"rgba(150,170,185,.13)",strokeDashArray:4,padding:{top:6,right:8,bottom:0,left:2}},
      xaxis:{type:"datetime",tickAmount:4,axisBorder:{show:false},axisTicks:{show:false},
        labels:{datetimeUTC:false,format:"dd/MM HH:mm",hideOverlappingLabels:true,
          style:{fontSize:"10px",colors:"#9EAEB6"}},
        title:{text:"Kwartierprijzen · €/kWh",style:{fontSize:"10px",fontWeight:400,color:"#94A5AE"}},
        crosshairs:{show:true,width:1,stroke:{color:"#9EAEB6",width:1,dashArray:3}},tooltip:{enabled:false}},
      tooltip:{enabled:false},
    },
  };
}

function apexPoints(starts, prices, plan, currentPlan, canSell, granted, quarter) {
  const points = {price:[], idle:[], charge:[], discharge:[], offer:[], sale:[], soc:[]};
  function pair(key, t, v) { points[key].push([t,v], [t + QUARTER - 1,v]); }
  for (const t of starts) {
    const slot = currentPlan ? plan.get(t) : undefined;
    const power = slot?.power_w;
    const price = prices.get(t)?.price ?? null;
    points.price.push([t,price]);
    if (price !== null && (t === starts.at(-1) || !prices.has(t+QUARTER))) {
      points.price.push([t+QUARTER-1,price]);
    }
    const soc = slot?.soc_end_pct;
    points.soc.push([t+QUARTER,Number.isFinite(soc) && soc >= 0 && soc <= 100 ? soc : null]);
    pair("idle",t,power === 0 ? 4.7 : null);
    pair("charge",t,power > 0 ? 4.7 : null);
    pair("discharge",t,power < 0 ? 4.7 : null);
    pair("offer",t,slot && canSell(t) ? 8.9 : null);
    pair("sale",t,slot && granted && t === quarter ? 8.9 : null);
  }
  return points;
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
        .chart-retry[hidden] { display:none; }
        .apex:empty { display: none; }
        ha-card.with-apex { padding: 0 0 12px; border: 1px solid rgba(117,181,176,.22); border-radius:18px;
          background:linear-gradient(145deg,rgba(37,99,91,.14),rgba(43,66,91,.075)),var(--card-background-color);
          box-shadow:none; overflow:hidden; }
        .with-apex .apex { --ha-card-border-width:0; --ha-card-box-shadow:none;
          --ha-card-background:transparent; --ha-card-border-color:transparent; }
        .with-apex header h2, .with-apex .current, .with-apex canvas { display:none; }
        .with-apex header, .with-apex .meta, .with-apex .legend, .with-apex .export,
        .with-apex .detail { margin-inline:16px; }
        .with-apex header { justify-content:flex-end; }
        .with-apex input { width:calc(100% - 32px); margin-inline:16px; }
        .with-apex .legend { margin-top:8px; }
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
        .soc-line { height: 0; border-top: 2px dashed #93b8cc; }
        .detail { margin: 4px 0 0; min-height: 2.5em; font-variant-numeric: tabular-nums; }
        input { width: 100%; margin: 4px 0; accent-color: var(--primary-color); }
      </style>
      <ha-card>
        <div class="apex"></div>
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
          <span><i class="soc-line"></i>Verwachte acculading</span>
        </div>
        <p class="export"></p>
        <button class="chart-retry" type="button" hidden>ApexCharts opnieuw laden</button>
        <input type="range" min="0" step="1" aria-label="Kies een kwartier">
        <p class="detail" aria-live="polite"></p>
      </ha-card>`;
    this.$ = (selector) => this.shadowRoot.querySelector(selector);
    this.$(".chart-retry").onclick = () => { this.triedApex = false; this.render(); };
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
  }

  setConfig(config) {
    this.config = { prices: "sensor.vp_prices", plan: "sensor.vp_plan", ...config };
    if (this.state) this.hass = this.state;
  }

  getCardSize() { return 6; }

  connectedCallback() {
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
    this.revision = (this.revision || 0) + 1;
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
    if (planExists) {
      const full = this.starts.find(t => t + QUARTER > this.now && this.plan.get(t)?.soc_end_pct === 100);
      if (full !== undefined) {
        const end = full + QUARTER;
        statuses.push("100% verwacht op " + this.clock.date.format(end) + " om " + this.clock.time.format(end));
      }
    }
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
    const apex = this.renderApex(currentPlan, canSell, firstDay, both, today);
    this.$("ha-card").classList.toggle("with-apex", apex);
    if (apex) this.apex.vpDrawSelection?.();
    else this.draw(index, currentPlan, canSell);
  }

  renderApex(currentPlan, canSell, firstDay, both, today) {
    if (!customElements.get("apexcharts-card")) {
      if (this.isConnected && !this.triedApex && this.state.callWS) {
        this.triedApex = true;
        this.$(".chart-retry").hidden = true;
        ensureApex(this.state).then(() => {
          if (!customElements.get("apexcharts-card")) throw Error("ApexCharts is nog niet geladen");
          if (this.isConnected) this.render();
        }).catch(() => { this.$(".chart-retry").hidden = false; });
      }
      return false;
    }
    this.$(".chart-retry").hidden = true;
    if (!this.priceEntity) return false;
    const quarter = Math.floor(this.now / QUARTER) * QUARTER;
    const configKey = [this.zone, this.dayKey, this.config.prices].join("|");
    const dataKey = [this.revision, quarter, currentPlan].join("|");
    if (this.apex && this.apexKey === configKey && this.apexDataKey === dataKey) return true;
    const container = this.$(".apex");
    try {
      if (!this.apex || this.apexKey !== configKey) {
        const chart = document.createElement("apexcharts-card");
        const offset = firstDay === today ? 0 : (this.starts[0] - this.clock.quarters(today)[0]) / 60000;
        const period = both ? "vandaag & morgen" : firstDay === today ? "vandaag" : "morgen";
        chart.setConfig(apexPlanConfig(this.config.prices, this.starts.length * 15, offset,
          "Stroomprijs · " + period + " · accuplan"));
        chart.vpMountHover = c => { chart.vpDrawSelection = mountHover(c, this); };
        container.replaceChildren(chart);
        this.apex = chart;
        this.apexKey = configKey;
      }
      this.apexPlanValid = currentPlan;
      const data = apexPoints(this.starts,this.prices,this.plan,currentPlan,canSell,
        this.lookahead && this.granted,quarter);
      // Only this child card sees the derived series. Keep its data generators independent of supplier schemas.
      const entity = {...this.priceEntity, attributes:{...this.priceEntity.attributes, vp_chart:data,
        vp_current_price:this.priceEntity.attributes.status === "ok" ? this.prices.get(quarter)?.price : null}};
      const states = Object.create(this.state.states, {[this.config.prices]:{value:entity, enumerable:true}});
      this.apex.hass = Object.create(this.state, {states:{value:states},
        locale:{value:{...this.state.locale, time_zone:"server"}}});
      this.apexDataKey = dataKey;
      return true;
    } catch (error) {
      console.warn("VitaPower: ApexCharts kon de grafiek niet opbouwen.", error);
      container.replaceChildren();
      this.apex = null;
      return false;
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

if (!customElements.get("vitapower-plan-card")) {
  customElements.define("vitapower-plan-card", VitaPowerPlanCard);
}
