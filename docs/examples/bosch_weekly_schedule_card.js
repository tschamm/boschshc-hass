/* Read-only weekly heating-schedule card for Bosch SHC schedule sensors. */
class BoschWeeklyScheduleCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = null;
    this._timer = null;
  }

  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error("entity is required");
    }
    this._config = {
      entity: config.entity,
      title: config.title || "Heizplan",
      show_labels: config.show_labels !== false,
    };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    this._timer = window.setInterval(() => this._render(), 60000);
  }

  disconnectedCallback() {
    if (this._timer !== null) {
      window.clearInterval(this._timer);
      this._timer = null;
    }
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return { columns: 18, min_columns: 12, rows: "auto" };
  }

  _formatTime(minutes) {
    const safe = Math.max(0, Math.min(1440, Number(minutes) || 0));
    const h = Math.floor(safe / 60);
    const m = safe % 60;
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
  }

  _formatTemp(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "";
    return `${Number.isInteger(n) ? n : n.toFixed(1)} °C`;
  }

  _dayKey(day) {
    return String(day || "").toUpperCase();
  }

  _todayKey() {
    const keys = ["SUNDAY", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"];
    return keys[new Date().getDay()];
  }

  _nowMinutes() {
    const now = new Date();
    return now.getHours() * 60 + now.getMinutes();
  }

  _segmentsForDay(profile, previousProfile) {
    const points = (profile.switch_points || [])
      .filter((p) => Number.isFinite(Number(p.start_time_minutes)) && Number.isFinite(Number(p.temperature)))
      .map((p) => ({
        start: Math.max(0, Math.min(1440, Number(p.start_time_minutes))),
        temp: Number(p.temperature),
      }))
      .sort((a, b) => a.start - b.start);

    if (!points.length) return [];

    const segments = [];
    const first = points[0];
    if (first.start > 0) {
      const prevPoints = (previousProfile && previousProfile.switch_points) || [];
      const lastPrev = prevPoints
        .map((p) => ({ start: Number(p.start_time_minutes), temp: Number(p.temperature) }))
        .filter((p) => Number.isFinite(p.start) && Number.isFinite(p.temp))
        .sort((a, b) => a.start - b.start)
        .at(-1);
      segments.push({
        start: 0,
        end: first.start,
        temp: lastPrev ? lastPrev.temp : first.temp,
      });
    }

    points.forEach((point, index) => {
      const end = index + 1 < points.length ? points[index + 1].start : 1440;
      if (end > point.start) {
        segments.push({ start: point.start, end, temp: point.temp });
      }
    });
    return segments;
  }

  _render() {
    if (!this._config) return;
    const entityId = this._config.entity;
    const stateObj = this._hass && this._hass.states ? this._hass.states[entityId] : null;
    const title = this._config.title;
    const entityName = (stateObj && stateObj.attributes && stateObj.attributes.friendly_name) || entityId;

    if (!stateObj) {
      this.shadowRoot.innerHTML = this._shell(title, `<div class="empty">Sensor nicht gefunden: ${this._esc(entityId)}</div>`);
      return;
    }

    if (stateObj.state === "unknown" || stateObj.state === "unavailable") {
      this.shadowRoot.innerHTML = this._shell(
        title,
        `<div class="empty">Der Bosch-Wochenplan wird noch geladen oder ist nicht verfügbar.<br><small>${this._esc(entityName)}</small></div>`
      );
      return;
    }

    const profiles = Array.isArray(stateObj.attributes.weekly_profiles)
      ? stateObj.attributes.weekly_profiles
      : [];
    if (!profiles.length) {
      this.shadowRoot.innerHTML = this._shell(title, `<div class="empty">Keine Wochenprofile verfügbar.</div>`);
      return;
    }

    const order = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"];
    const labels = {
      MONDAY: "Montag",
      TUESDAY: "Dienstag",
      WEDNESDAY: "Mittwoch",
      THURSDAY: "Donnerstag",
      FRIDAY: "Freitag",
      SATURDAY: "Samstag",
      SUNDAY: "Sonntag",
    };
    const ordered = order
      .map((key) => profiles.find((p) => this._dayKey(p.day) === key))
      .filter(Boolean);
    const profileIndex = new Map(ordered.map((p, i) => [p, i]));
    const temps = ordered
      .flatMap((p) => (p.switch_points || []).map((pt) => Number(pt.temperature)))
      .filter(Number.isFinite);
    const minTemp = temps.length ? Math.min(...temps) : 18;
    const maxTemp = temps.length ? Math.max(...temps) : 22;
    const span = Math.max(1, maxTemp - minTemp);
    const today = this._todayKey();
    const nowMinutes = this._nowMinutes();
    const profileState = stateObj.state;

    const colorFor = (temp) => {
      const ratio = Math.max(0, Math.min(1, (Number(temp) - minTemp) / span));
      const hue = 205 - ratio * 155;
      return `hsl(${Math.round(hue)} 58% 43%)`;
    };

    const ticks = [0, 240, 480, 720, 960, 1200, 1440]
      .map((m) => `<span style="left:${(m / 1440) * 100}%">${m === 1440 ? "24" : String(m / 60).padStart(2, "0")}</span>`)
      .join("");

    const rows = ordered.map((profile) => {
      const idx = profileIndex.get(profile);
      const previous = idx > 0 ? ordered[idx - 1] : ordered[ordered.length - 1];
      const segments = this._segmentsForDay(profile, previous);
      const isToday = this._dayKey(profile.day) === today;
      const blocks = segments.map((seg) => {
        const width = ((seg.end - seg.start) / 1440) * 100;
        if (width <= 0) return "";
        const label = this._config.show_labels
          ? `<span class="seg-time">${this._formatTime(seg.start)}</span><span class="seg-temp">${this._formatTemp(seg.temp)}</span>`
          : "";
        return `<div class="seg" style="left:${(seg.start / 1440) * 100}%;width:${width}%;background:${colorFor(seg.temp)}">${label}</div>`;
      }).join("");
      const nowLine = isToday
        ? `<div class="now-line" style="left:${(nowMinutes / 1440) * 100}%"><span>jetzt</span></div>`
        : "";
      return `<div class="row${isToday ? " today" : ""}">
        <div class="day">${labels[this._dayKey(profile.day)] || this._esc(profile.day)}${isToday ? '<span class="today-dot">Heute</span>' : ""}</div>
        <div class="track"><div class="grid-lines"></div>${blocks}${nowLine}</div>
      </div>`;
    }).join("");

    const profileLabel = profileState === "system" ? "Systemplan" : profileState === "custom" ? "Eigener Plan" : profileState;
    const html = `
      <div class="header">
        <div>
          <div class="title">${this._esc(title)}</div>
          <div class="subtitle">${this._esc(entityName)}</div>
        </div>
        <div class="profile-pill">${this._esc(profileLabel)}</div>
      </div>
      <div class="axis"><div class="day-spacer"></div><div class="ticks">${ticks}</div></div>
      <div class="rows">${rows}</div>
      <div class="legend"><span>Kalt</span><span class="legend-bar"></span><span>Warm</span><span class="legend-range">${this._formatTemp(minTemp)} – ${this._formatTemp(maxTemp)}</span></div>
    `;
    this.shadowRoot.innerHTML = this._shell("", html);
  }

  _shell(title, body) {
    return `
      <style>
        :host { display:block; }
        ha-card { padding: 16px; }
        .card { font-family: var(--paper-font-body1_-_font-family, var(--primary-font-family, sans-serif)); color: var(--primary-text-color, var(--primary-text-color, #333)); }
        .header { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:14px; }
        .title { font-size: 1.05rem; font-weight:600; letter-spacing:.01em; }
        .subtitle { color: var(--secondary-text-color, #777); font-size:.8rem; margin-top:2px; }
        .profile-pill { border:1px solid var(--divider-color, #ddd); border-radius:999px; padding:4px 10px; font-size:.78rem; color:var(--secondary-text-color, #666); white-space:nowrap; }
        .axis { display:grid; grid-template-columns:64px 1fr; margin-bottom:5px; }
        .ticks { position:relative; height:18px; color:var(--secondary-text-color, #777); font-size:.7rem; font-variant-numeric:tabular-nums; }
        .ticks span { position:absolute; transform:translateX(-50%); white-space:nowrap; }
        .ticks span:first-child { transform:none; }
        .ticks span:last-child { transform:translateX(-100%); }
        .rows { display:flex; flex-direction:column; gap:8px; }
        .row { display:grid; grid-template-columns:64px 1fr; align-items:center; }
        .day { font-size:.78rem; color:var(--secondary-text-color, #666); padding-right:8px; display:flex; flex-direction:column; line-height:1.15; }
        .row.today .day { color:var(--primary-text-color, #222); font-weight:700; }
        .today-dot { font-size:.58rem; font-weight:500; color:var(--primary-color, #03a9f4); text-transform:uppercase; letter-spacing:.04em; margin-top:2px; }
        .track { position:relative; height:36px; background:var(--secondary-background-color, rgba(127,127,127,.12)); border-radius:7px; overflow:hidden; }
        .grid-lines { position:absolute; inset:0; z-index:1; pointer-events:none; opacity:.65; background-image:repeating-linear-gradient(to right, rgba(255,255,255,.45) 0, rgba(255,255,255,.45) 1px, transparent 1px, transparent calc(100% / 24)); }
        .seg { position:absolute; top:0; bottom:0; display:flex; flex-direction:column; justify-content:center; padding:0 5px; box-sizing:border-box; border-right:1px solid rgba(255,255,255,.25); color:#fff; overflow:hidden; white-space:nowrap; }
        .seg-time { font-size:.66rem; opacity:.92; line-height:1.05; }
        .seg-temp { font-size:.74rem; font-weight:600; line-height:1.1; }
        .now-line { position:absolute; top:0; bottom:0; width:2px; background:var(--error-color, #e53935); box-shadow:0 0 0 1px rgba(255,255,255,.65); z-index:2; }
        .now-line span { display:none; }
        .legend { display:flex; align-items:center; gap:6px; margin-top:12px; color:var(--secondary-text-color, #888); font-size:.68rem; }
        .legend-bar { width:58px; height:6px; border-radius:99px; background:linear-gradient(90deg, hsl(205 58% 43%), hsl(50 58% 43%)); }
        .legend-range { margin-left:auto; opacity:.85; }
        .empty { color:var(--secondary-text-color, #777); font-size:.85rem; padding:12px 0 6px; line-height:1.5; }
        @media (max-width:520px) { .seg-time { font-size:.6rem; } .seg-temp { font-size:.68rem; } .ticks { font-size:.62rem; } .legend-range { display:none; } }
      </style>
      <ha-card><div class="card">${title ? `<div class="title">${this._esc(title)}</div><div style="height:8px"></div>` : ""}${body}</div></ha-card>
    `;
  }

  _esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
}

if (!customElements.get("bosch-weekly-schedule-card")) {
  customElements.define("bosch-weekly-schedule-card", BoschWeeklyScheduleCard);
}
