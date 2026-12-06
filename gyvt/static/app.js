// GetYourVidTogether – logika interfejsu (Alpine.js, bez budowania).

const REC_LABELS = { compress: "Kompresuj", maybe: "Do rozważenia", skip: "Nie warto", error: "Błąd" };
const ENC_INFO = {
  av1_nvenc: "AV1 na karcie NVIDIA", av1_amf: "AV1 na karcie AMD", av1_qsv: "AV1 na Intel Quick Sync",
  libsvtav1: "AV1 na procesorze (najlepsza jakość/rozmiar, wolniej)",
  hevc_nvenc: "HEVC na karcie NVIDIA", hevc_amf: "HEVC na karcie AMD", hevc_qsv: "HEVC na Intel Quick Sync",
  libx265: "HEVC na procesorze",
};
const nf1 = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 1, minimumFractionDigits: 1 });
const nf0 = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 0 });

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* pusta odpowiedź */ }
  if (!res.ok) throw new Error((data && data.detail) || `Błąd ${res.status}`);
  return data;
}

function gyvt() {
  return {
    tab: "library",
    meta: {},
    roots: [],
    rootId: null,
    files: [],
    pathInput: "",
    forceRescan: false,
    picking: false,
    scan: { running: false },
    diag: { running: false, result: null },
    filter: "all",
    search: "",
    sortKey: "rel_path",
    sortDir: 1,
    limit: 300,
    openId: null,
    toast: null,

    filters: [
      { key: "all", label: "Wszystkie" },
      { key: "compress", label: "Kompresuj" },
      { key: "maybe", label: "Do rozważenia" },
      { key: "skip", label: "Nie warto" },
      { key: "error", label: "Błędy" },
    ],
    columns: [
      { key: "name", label: "Plik", sort: "rel_path" },
      { key: "size", label: "Rozmiar", sort: "size" },
      { key: "video", label: "Wideo", sort: "height" },
      { key: "dur", label: "Czas", sort: "duration" },
      { key: "br", label: "Bitrate", sort: "video_bitrate" },
      { key: "bpp", label: "bpp", sort: "bpp" },
      { key: "audio", label: "Audio", sort: "audio_tracks" },
      { key: "est", label: "Po kompr.", sort: "est_size" },
      { key: "gain", label: "Zysk", sort: "est_saving" },
      { key: "rec", label: "Rekomendacja", sort: "recommendation" },
    ],

    get ffmpegOk() {
      return !!(this.meta.checks && this.meta.checks.ffmpeg_ok && this.meta.checks.ffprobe_ok);
    },

    async init() {
      try {
        this.meta = await api("GET", "/api/info");
        this.diag = await api("GET", "/api/diagnostics");
        await this.loadRoots();
        if (this.roots.length) await this.selectRoot(this.roots[0]);
        const s = await api("GET", "/api/scan/status");
        if (s.running) { this.scan = s; this.pollScan(); }
      } catch (e) {
        this.notify("Nie mogę połączyć się z aplikacją: " + e.message, "bad");
      }
    },

    notify(text, kind = "ok") {
      this.toast = { text, kind };
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => (this.toast = null), 6000);
    },

    // ---------------------------------------------------------------- foldery
    async loadRoots() { this.roots = await api("GET", "/api/roots"); },

    async selectRoot(r) {
      this.rootId = r.id;
      this.pathInput = r.path;
      this.openId = null;
      this.limit = 300;
      this.files = await api("GET", "/api/files?root_id=" + r.id);
    },

    async forgetRoot(r) {
      if (!confirm(`Usunąć "${r.path}" z listy aplikacji?\n\nPliki na dysku NIE zostaną ruszone – znikną tylko wyniki skanu.`)) return;
      try {
        await api("DELETE", "/api/roots/" + r.id);
        if (this.rootId === r.id) { this.rootId = null; this.files = []; }
        await this.loadRoots();
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async pickFolder() {
      this.picking = true;
      try {
        const r = await api("POST", "/api/pick-folder?initial=" + encodeURIComponent(this.pathInput || ""));
        if (r.path) this.pathInput = r.path;
      } catch (e) { this.notify(e.message, "bad"); }
      finally { this.picking = false; }
    },

    // ---------------------------------------------------------------- skan
    async startScan() {
      const path = this.pathInput.trim();
      if (!path || this.scan.running) return;
      try {
        this.scan = await api("POST", "/api/scan", { path, force: this.forceRescan });
        this.pollScan();
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async cancelScan() { await api("POST", "/api/scan/cancel"); },

    pollScan() {
      clearTimeout(this._scanTimer);
      const tick = async () => {
        try { this.scan = await api("GET", "/api/scan/status"); } catch (_) { /* spróbuj ponownie */ }
        if (this.scan.running) { this._scanTimer = setTimeout(tick, 700); return; }
        await this.loadRoots();
        const r = this.roots.find((x) => x.id === this.scan.root_id);
        if (r) await this.selectRoot(r);
        if (this.scan.message) this.notify(this.scan.message, "bad");
        else if (this.scan.cancelled) this.notify("Skan przerwany – zapisane wyniki zostają.", "warn");
        else this.notify(`Skan zakończony: ${this.scan.total} plików` +
          (this.scan.errors ? `, błędy odczytu: ${this.scan.errors}` : "") +
          (this.scan.removed ? `, usunięte z dysku: ${this.scan.removed}` : ""));
      };
      tick();
    },

    scanPct() { return this.scan.total ? Math.round((this.scan.done / this.scan.total) * 100) : 0; },

    // ---------------------------------------------------------------- lista
    byRec(rec) { return this.files.filter((f) => f.recommendation === rec); },
    selected() { return this.files.filter((f) => f.selected); },
    sum(list, key) { return list.reduce((a, f) => a + (f[key] || 0), 0); },
    archiveAfter() {
      const sel = this.selected();
      return this.sum(this.files, "size") - (this.sum(sel, "size") - this.sum(sel, "est_size"));
    },

    visible() {
      const q = this.search.trim().toLowerCase();
      let list = this.files;
      if (this.filter !== "all") list = list.filter((f) => f.recommendation === this.filter);
      if (q) list = list.filter((f) => f.rel_path.toLowerCase().includes(q));
      const k = this.sortKey, d = this.sortDir;
      return [...list].sort((a, b) => {
        const x = a[k], y = b[k];
        if (x == null && y == null) return 0;
        if (x == null) return 1;
        if (y == null) return -1;
        if (typeof x === "string") return x.localeCompare(y, "pl") * d;
        return (x - y) * d;
      });
    },

    sortBy(key) {
      if (this.sortKey === key) this.sortDir *= -1;
      else { this.sortKey = key; this.sortDir = key === "rel_path" || key === "recommendation" ? 1 : -1; }
    },

    allVisibleSelected() {
      const v = this.visible().filter((f) => f.recommendation !== "error");
      return v.length > 0 && v.every((f) => f.selected);
    },

    async setSelected(list, value) {
      list = list.filter((f) => f.recommendation !== "error");
      if (!list.length) return;
      list.forEach((f) => (f.selected = value));
      try { await api("POST", "/api/files/select", { ids: list.map((f) => f.id), selected: value }); }
      catch (e) { list.forEach((f) => (f.selected = !value)); this.notify(e.message, "bad"); }
    },

    selectVisible(value) { this.setSelected(this.visible(), value); },

    toggleOpen(f) { this.openId = this.openId === f.id ? null : f.id; },
    openFile() { return this.files.find((f) => f.id === this.openId) || null; },

    async openInExplorer(path) {
      try { await api("POST", "/api/open-folder?path=" + encodeURIComponent(path)); }
      catch (e) { this.notify(e.message, "bad"); }
    },

    // ---------------------------------------------------------------- diagnostyka
    openDiag() {
      this.tab = "diag";
      if (!this.diag.result && !this.diag.running) this.runDiag();
    },

    async runDiag() {
      try { this.diag = await api("POST", "/api/diagnostics/run"); } catch (e) { this.notify(e.message, "bad"); return; }
      const tick = async () => {
        try { this.diag = await api("GET", "/api/diagnostics"); } catch (_) { /* ignoruj */ }
        if (this.diag.running) setTimeout(tick, 800);
        else this.meta = await api("GET", "/api/info");
      };
      setTimeout(tick, 500);
    },

    encInfo(name) { return ENC_INFO[name] || ""; },

    // ---------------------------------------------------------------- formatowanie
    recLabel(r) { return REC_LABELS[r] || "—"; },
    baseName(p) { const i = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\")); return p.slice(i + 1); },
    dirName(p) { const i = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\")); return i > 0 ? p.slice(0, i) : ""; },
    shortPath(p) { return p.length > 42 ? "…" + p.slice(-40) : p; },

    fmtBytes(b) {
      if (b == null || isNaN(b)) return "";
      const abs = Math.abs(b);
      if (abs >= 1e12) return nf1.format(b / 1e12) + " TB";
      if (abs >= 1e9) return nf1.format(b / 1e9) + " GB";
      if (abs >= 1e6) return nf0.format(b / 1e6) + " MB";
      return nf0.format(b / 1e3) + " kB";
    },
    fmtRate(bps) { return bps ? nf1.format(bps / 1e6) + " Mb/s" : ""; },
    fmtDur(s) {
      if (!s) return "";
      s = Math.round(s);
      const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
      const pad = (n) => String(n).padStart(2, "0");
      return h ? `${h}:${pad(m)}:${pad(sec)}` : `${m}:${pad(sec)}`;
    },
    resLabel(f) {
      if (!f.width) return "";
      const fps = f.fps ? (Math.abs(f.fps - Math.round(f.fps)) < 0.05 ? Math.round(f.fps) : f.fps.toFixed(2)) : "?";
      return `${f.width}×${f.height}@${fps}`;
    },
  };
}
