// GetYourVidTogether – logika interfejsu (Alpine.js, bez budowania).

const REC_LABELS = { compress: "Kompresuj", maybe: "Do rozważenia", skip: "Nie warto", error: "Błąd" };
const ENC_INFO = {
  av1_nvenc: "AV1 na karcie NVIDIA", av1_amf: "AV1 na karcie AMD", av1_qsv: "AV1 na Intel Quick Sync",
  libsvtav1: "AV1 na procesorze (najlepsza jakość/rozmiar, wolniej)",
  hevc_nvenc: "HEVC na karcie NVIDIA", hevc_amf: "HEVC na karcie AMD", hevc_qsv: "HEVC na Intel Quick Sync",
  libx265: "HEVC na procesorze",
};
// Wynik kompresji większy (albo prawie taki) jak oryginał – zamiast niego kopia oryginału (encode_queue.NO_GAIN_PREFIX)
const isNoGain = (err) => (err || "").startsWith("Kompresja nic nie dała");
// Obraz wyniku nie zgadzał się z oryginałem – zamiast niego kopia oryginału (encode_queue.VISUAL_FAIL_PREFIX)
const isVisualFail = (err) => (err || "").startsWith("Obraz po kompresji nie zgadzał się");
const JOB_LABELS = { queued: "W kolejce", running: "Kodowanie", done: "Zakodowany", failed: "Błąd", cancelled: "Przerwany" };
const FALLBACK_ENCODERS = [
  { name: "libsvtav1", codec: "AV1", hw: "CPU" }, { name: "av1_nvenc", codec: "AV1", hw: "NVIDIA" },
  { name: "av1_amf", codec: "AV1", hw: "AMD" }, { name: "av1_qsv", codec: "AV1", hw: "Intel" },
  { name: "libx265", codec: "HEVC", hw: "CPU" }, { name: "hevc_nvenc", codec: "HEVC", hw: "NVIDIA" },
  { name: "hevc_amf", codec: "HEVC", hw: "AMD" }, { name: "hevc_qsv", codec: "HEVC", hw: "Intel" },
];
const nf1 = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 1, minimumFractionDigits: 1 });
const nf2f = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 2, minimumFractionDigits: 2 });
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
    queue: { running: false, current: null, stats: { counts: {} }, jobs: [], qualities: {}, settings: null },
    settingsForm: { encoder: "auto", quality: "balanced", low_priority: true, cpu_extra: false, all_cores: true, container: "mp4", verify_mode: "full",
                    parallel: "auto", after_queue: "none", name_suffix: "" },
    _since: null,
    folder: "",
    treeNodes: [],
    treeAll: { count: 0, ready: 0, queued: 0 },
    treeWidth: 330,
    _treeMap: new Map(),
    expanded: {},
    openPlan: null,
    arch: null,
    check: { open: false, rootId: null, path: "", mode: "quick", status: null, result: null, error: "", closing: false, busy: false, changed: [] },
    finish: { open: false, rootId: null, path: "", data: null, error: "", includePending: false, includeExtras: true, startQueue: true, busy: false },
    extrasCopy: { running: false, errors: [] },
    overview: null,
    logView: { open: false, data: null },
    queueScope: (() => { try { return localStorage.getItem("gyvt.queueScope") || "current"; } catch (_) { return "current"; } })(),
    shares: [],
    newShare: "",
    backups: { backups: [] },
    _sharesTimer: null,
    _archTimer: null,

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
      { key: "status", label: "Status", sort: "status" },
    ],

    get ffmpegOk() {
      return !!(this.meta.checks && this.meta.checks.ffmpeg_ok && this.meta.checks.ffprobe_ok);
    },

    async init() {
      this.$watch("files", () => this.rebuildTree());
      this.initTreeResize();
      try {
        this.meta = await api("GET", "/api/info");
        this.diag = await api("GET", "/api/diagnostics");
        await this.loadRoots();
        let saved = null;
        try { saved = Number(localStorage.getItem("gyvt.root")); } catch (_) { /* brak localStorage */ }
        const start = this.roots.find((r) => r.id === saved) || this.roots[0];
        if (start) await this.selectRoot(start);
        else this.tab = "shares";
        this.loadShares();
        this.loadBackups().then(() => {
          if (this.backups.restored_message) this.notify(this.backups.restored_message);
        });
        const s = await api("GET", "/api/scan/status");
        if (s.running) { this.scan = s; this.pollScan(); }
        this.pollExtras();
        await this.pollQueue(true);
        this.queueLoop();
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

    currentRoot() { return this.roots.find((r) => r.id === this.rootId) || null; },

    async pickOutput() {
      const root = this.currentRoot();
      if (!root) return;
      try {
        const r = await api("POST", "/api/pick-folder?initial=" + encodeURIComponent(root.output_exists ? root.output : root.path));
        if (r.path) await this.setOutput(r.path);
      } catch (e) {
        // Okno wyboru niedostępne – pozwól wpisać ścieżkę ręcznie.
        const typed = prompt("Wpisz pełną ścieżkę folderu docelowego:", root.output);
        if (typed) await this.setOutput(typed);
      }
    },

    async setOutput(path) {
      const root = this.currentRoot();
      if (!root) return;
      try {
        const r = await api("PUT", `/api/roots/${root.id}/output`, { path });
        await this.loadRoots();
        this.notify("Folder docelowy: " + r.output);
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async selectRoot(r) {
      if (!r) return;
      this.folder = "";
      this.arch = null;
      try { localStorage.setItem("gyvt.root", String(r.id)); } catch (_) { /* ignoruj */ }
      this.expanded = {};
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
        if (!this.rootId && this.roots.length) await this.selectRoot(this.roots[0]);
        await this.loadShares();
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
        this.loadShares();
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
    relOf(f) { return f.rel_path.replace(/\\/g, "/"); },
    isReady(f) {
      return (f.job_status === "done" && f.verify_status === "passed") ||
             (f.archive_kind === "copy" && f.archive_status === "done");
    },
    pct(a, b) { return b ? Math.min(100, (a / b) * 100) : 0; },

    // Drzewo folderów: liczone raz przy każdej zmianie listy plików (nie przy każdym rysowaniu).
    rebuildTree() {
      const nodes = new Map();
      const all = { count: 0, ready: 0, queued: 0 };
      for (const f of this.files) {
        const ready = this.isReady(f);
        const queued = !ready && this.isActive(f);
        all.count++; if (ready) all.ready++; if (queued) all.queued++;
        const parts = this.relOf(f).split("/");
        parts.pop();
        let path = "";
        for (let i = 0; i < parts.length; i++) {
          const parent = path || null;
          path = path ? path + "/" + parts[i] : parts[i];
          let n = nodes.get(path);
          if (!n) {
            n = { path, name: parts[i], depth: i, parent, count: 0, size: 0, ready: 0, queued: 0, children: 0 };
            nodes.set(path, n);
            if (parent && nodes.get(parent)) nodes.get(parent).children++;
          }
          n.count++; n.size += f.size || 0; if (ready) n.ready++; if (queued) n.queued++;
        }
      }
      this._treeMap = nodes;
      this.treeNodes = [...nodes.values()].sort((a, b) => a.path.localeCompare(b.path, "pl"));
      this.treeAll = all;
    },
    treeRows() {
      return this.treeNodes.filter((n) => {
        let p = n.parent;
        while (p) {
          if (!this.expanded[p]) return false;
          p = (this._treeMap.get(p) || {}).parent;
        }
        return true;
      });
    },
    toggleNode(path) { this.expanded = { ...this.expanded, [path]: !this.expanded[path] }; },
    expandAll(open) {
      const next = {};
      if (open) for (const n of this.treeNodes) if (n.children) next[n.path] = true;
      this.expanded = next;
    },
    setFolder(path) {
      this.folder = path;
      this.limit = 300;
      // Rozwiń folder i wszystkich jego rodziców – zaznaczony folder zawsze widać w drzewie.
      const next = { ...this.expanded };
      let p = path;
      while (p) {
        if ((this._treeMap.get(p) || {}).children || p !== path) next[p] = true;
        p = (this._treeMap.get(p) || {}).parent;
      }
      this.expanded = next;
    },
    isActive(f) {
      return ["queued", "running"].includes(f.job_status) || ["queued", "running"].includes(f.archive_status);
    },
    isAncestor(path) { return !!this.folder && this.folder.startsWith(path + "/"); },
    folderNode() { return this.folder ? this._treeMap.get(this.folder) : this.treeAll; },
    crumbs() {
      if (!this.folder) return [];
      const parts = this.folder.split("/");
      return parts.map((name, i) => ({ name, path: parts.slice(0, i + 1).join("/") }));
    },
    progressLabel(n) {
      return `${n.ready}/${n.count}` + (n.size != null ? ` · ${this.fmtBytes(n.size)}` : ` · ${this.fmtBytes(this.sum(this.files, "size"))}`);
    },
    progressTitle(n) {
      const p = Math.floor(this.pct(n.ready, n.count));
      return `gotowe ${n.ready} z ${n.count} (${p}%)` + (n.queued ? `, w kolejce/w trakcie ${n.queued}` : "");
    },
    initTreeResize() {
      // v0.6: panel jest domyślnie szerszy – starsze zapamiętane szerokości poniżej 330 px podnosimy.
      try { const w = Number(localStorage.getItem("gyvt.treeWidth")); if (w >= 330 && w <= 700) this.treeWidth = w; } catch (_) { /* brak localStorage */ }
      const save = () => {
        const el = this.$refs.tree;
        if (!el) return;
        const w = Math.round(el.getBoundingClientRect().width);
        if (w >= 260 && w !== this.treeWidth) {
          this.treeWidth = w;
          try { localStorage.setItem("gyvt.treeWidth", String(w)); } catch (_) { /* ignoruj */ }
        }
      };
      document.addEventListener("mouseup", save);
    },
    scoped() {
      if (this.folder === "") return this.files;
      const prefix = this.folder + "/";
      return this.files.filter((f) => this.relOf(f).startsWith(prefix));
    },
    scopedRec(rec) { return this.scoped().filter((f) => f.recommendation === rec); },
    selected() { return this.files.filter((f) => f.selected); },
    sum(list, key) { return list.reduce((a, f) => a + (f[key] || 0), 0); },
    archiveAfter() {
      const sel = this.selected();
      return this.sum(this.files, "size") - (this.sum(sel, "size") - this.sumEst(sel));
    },

    visible() {
      const q = this.search.trim().toLowerCase();
      let list = this.scoped();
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

    toggleOpen(f) {
      this.openId = this.openId === f.id ? null : f.id;
      this.openPlan = null;
      if (this.openId) this.loadPlan(f.id);
    },
    async loadPlan(id) {
      try { const p = await api("GET", `/api/files/${id}/plan`); if (this.openId === id) this.openPlan = p; }
      catch (_) { /* szczegóły bez planu */ }
    },
    openFile() { return this.files.find((f) => f.id === this.openId) || null; },

    async openInExplorer(path) {
      try { await api("POST", "/api/open-folder?path=" + encodeURIComponent(path)); }
      catch (e) { this.notify(e.message, "bad"); }
    },

    // ---------------------------------------------------------------- kolejka
    queueLoop() {
      // Szybko, gdy coś się koduje albo patrzysz na Kolejkę; wolno w tle (dla licznika w zakładce).
      const fast = this.tab === "queue" || this.queue.current;
      setTimeout(async () => { await this.pollQueue(); this.queueLoop(); }, fast ? 1000 : 4000);
    },

    async pollQueue(first = false) {
      let q;
      const since = this._since;
      const params = [];
      if (since != null) params.push("since=" + since);
      if (this.queueScope === "current" && this.rootId) params.push("root_id=" + this.rootId);
      try { q = await api("GET", "/api/queue" + (params.length ? "?" + params.join("&") : "")); } catch (_) { return; }
      this.queue = q;
      this._since = q.now;
      if (first && q.settings) this.settingsForm = { ...q.settings, parallel: String(q.settings.parallel) };
      // Akcja po kolejce jest jednorazowa – serwer sam ją kasuje po wykonaniu, pokaż to w formularzu.
      if (q.settings && this.settingsForm.after_queue !== q.settings.after_queue) this.settingsForm.after_queue = q.settings.after_queue;
      if (first || since == null || !this.rootId) return;
      // Odśwież w Archiwum tylko pliki, których dotyczyły zmiany w kolejce.
      const changed = q.changed_files;
      if (changed === null) {
        this.files = await api("GET", "/api/files?root_id=" + this.rootId);
      } else if (changed && changed.length) {
        const fresh = await api("GET", "/api/files?ids=" + changed.join(","));
        const byId = new Map(fresh.map((f) => [f.id, f]));
        this.files = this.files.map((f) => byId.get(f.id) || f);
        if (this.openId && byId.has(this.openId)) this.loadPlan(this.openId);
      }
      if ((changed === null || (changed && changed.length)) && this.tab === "archive") {
        clearTimeout(this._archTimer);
        this._archTimer = setTimeout(() => this.loadArchive(), 1500);
      }
      if ((changed === null || (changed && changed.length)) && this.tab === "shares") {
        clearTimeout(this._sharesTimer);
        this._sharesTimer = setTimeout(() => this.loadShares(), 1500);
      }
    },

    // ---------------------------------------------------------------- archiwum docelowe
    async openArchive() {
      this.tab = "archive";
      await this.loadArchive();
    },
    async loadArchive() {
      if (!this.rootId) return;
      try {
        this.arch = await api("GET", `/api/archive/${this.rootId}`);
      } catch (e) { this.notify(e.message, "bad"); }
    },

    // ---------------------------------------------------------------- udziały
    async loadShares() {
      try { this.shares = await api("GET", "/api/shares"); } catch (_) { /* spróbuj później */ }
      try { this.overview = await api("GET", "/api/stats/overview"); } catch (_) { /* spróbuj później */ }
    },
    async openShares() {
      this.tab = "shares";
      await this.loadShares();
    },
    async switchShare(id) {
      const r = this.roots.find((x) => x.id === id);
      if (!r) return;
      await this.selectRoot(r);
      if (this.queueScope === "current") this.pollQueue();
      if (this.tab === "archive") await this.loadArchive();
    },
    async openShare(s, tab) {
      await this.switchShare(s.id);
      if (tab === "archive") await this.openArchive();
      else this.tab = tab;
    },
    addShare() {
      if (!this.newShare.trim() || this.scan.running) return;
      this.pathInput = this.newShare.trim();
      this.newShare = "";
      this.startScan();
    },
    async pickNewShare() {
      this.picking = true;
      try {
        const r = await api("POST", "/api/pick-folder?initial=" + encodeURIComponent(this.newShare || ""));
        if (r.path) this.newShare = r.path;
      } catch (e) { this.notify(e.message, "bad"); }
      finally { this.picking = false; }
    },
    rescanShare(s) {
      if (!s || this.scan.running) return;
      this.pathInput = s.path;
      this.startScan();
    },

    // ---------------------------------------------------------------- kopie zapasowe
    async loadBackups() {
      try { this.backups = await api("GET", "/api/backups"); } catch (_) { /* ignoruj */ }
    },
    async createBackup() {
      try { const b = await api("POST", "/api/backups"); await this.loadBackups(); this.notify("Utworzono kopię: " + b.name); }
      catch (e) { this.notify(e.message, "bad"); }
    },
    async restoreBackup(b) {
      if (!confirm(`Przywrócić stan aplikacji z ${new Date(b.created * 1000).toLocaleString("pl-PL")}?\n\n` +
                   "Zmiany po tej chwili (skany, kolejka, ustawienia) zostaną zastąpione. Obecny stan zostanie najpierw " +
                   "zapisany jako osobna kopia. Pliki na dysku nie są ruszane.")) return;
      try { await api("POST", `/api/backups/${encodeURIComponent(b.name)}/restore`); await this.loadBackups(); }
      catch (e) { this.notify(e.message, "bad"); }
    },
    async cancelRestore() {
      try { await api("POST", "/api/backups/cancel-restore"); await this.loadBackups(); } catch (e) { this.notify(e.message, "bad"); }
    },
    archIds(state) {
      if (!this.arch) return [];
      return Object.entries(this.arch.per_file).filter(([, st]) => st === state).map(([id]) => Number(id));
    },
    archCount(state) {
      const st = this.arch && this.arch.states.find((s) => s.key === state);
      return st ? st.count : 0;
    },
    completeSummary() {
      if (!this.arch) return "";
      const parts = [];
      if (this.archCount("to_copy")) parts.push(`${this.archCount("to_copy")} kopii bez zmian`);
      if (this.archCount("to_move")) parts.push(`${this.archCount("to_move")} przeniesień z _gyvt_staging`);
      if (this.archCount("needs_verify")) parts.push(`${this.archCount("needs_verify")} weryfikacji`);
      if (parts.length) return "Do zrobienia w tym udziale: " + parts.join(", ") + ". Przed dodaniem do kolejki zobaczysz listę plików.";
      if (this.arch.complete) return "Archiwum jest kompletne – nie ma nic do zrobienia.";
      const attention = this.arch.states.filter((x) => x.group === "attention").reduce((a, x) => a + x.count, 0);
      const waiting = this.archCount("pending") || this.archCount("in_progress");
      if (attention)
        return `${attention} nagrań wymaga Twojej decyzji – zobacz pozycje oznaczone „!” powyżej (przyciski po prawej).` +
               (waiting ? " Reszta czeka na kompresję albo jest w trakcie." : "");
      if (waiting)
        return "Reszta nagrań czeka na kompresję albo jest w trakcie – archiwum dokończy się samo, gdy kolejka je przetworzy.";
      return "Nic do zrobienia automatycznie.";
    },

    // ---------------------------------------------------------------- okno „Sprawdź archiwum”
    async openCheck(share) {
      if (!share) return;
      this.check = { open: true, rootId: share.id, path: share.path, output: share.output, mode: "quick", status: null,
                     result: null, error: "", closing: false, busy: false, changed: [] };
      try {
        const st = await api("GET", "/api/validate/status");
        if (st.running) { this.check.status = st; if (st.root_id !== share.id) this.check.error = `Trwa sprawdzanie udziału ${st.root}.`; this.pollCheck(); }
        const r = await api("GET", `/api/shares/${share.id}/validation`);
        this.check.result = r.result;
        this.check.changed = r.changed_file_ids || [];
        if (r.result) this.check.mode = r.result.visual ? "visual" : r.result.deep ? "deep" : "quick";
      } catch (e) { this.check.error = e.message; }
    },
    closeCheck() { this.check.open = false; },
    async openClose(share) {
      await this.openCheck(share);
      this.check.closing = true;
      this.check.openedAt = Date.now() / 1000;  // zakończyć można tylko po sprawdzeniu zrobionym w tym oknie
      if (!this.checkRunning()) this.check.mode = "deep";
    },
    checkCanClose() {
      const r = this.check.result;
      return !!(this.check.closing && r && r.ok_all && !this.checkRunning() && r.root_id === this.check.rootId
                && r.checked_at >= (this.check.openedAt || 0) - 1);
    },
    async closeShare() {
      if (!this.checkCanClose()) return;
      this.check.busy = true;
      try {
        await api("POST", `/api/shares/${this.check.rootId}/close`, { checked_at: this.check.result.checked_at });
        const path = this.check.path;
        this.closeCheck();
        await this.loadRoots();
        await this.loadShares();
        this.notify(`Udział ${path} zakończony. Oryginały możesz teraz usunąć sam – karta pokaże, gdy ich już nie będzie.`);
      } catch (e) { this.check.error = e.message; }
      finally { this.check.busy = false; }
    },
    activeShareList() { return this.shares.filter((s) => !s.closed); },
    closedShareList() { return this.shares.filter((s) => s.closed); },
    async reopenShare(s) {
      if (!confirm(`Otworzyć ponownie udział "${s.path}"?\n\nZniknie oznaczenie „zakończony”. Możesz poprawić pojedyncze nagrania (np. wrzucić z powrotem oryginał i zakodować go ponownie), sprawdzić archiwum i zakończyć udział jeszcze raz. Nagrania, których oryginałów już nie ma, zostają w pamięci aplikacji (także po ponownym skanie), lista pozostałych plików z chwili zakończenia też.`)) return;
      try {
        await api("POST", `/api/shares/${s.id}/reopen`);
        await this.loadRoots();
        await this.loadShares();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    checkRunning() { return !!(this.check.status && this.check.status.running); },
    async startCheck() {
      this.check.error = "";
      try {
        this.check.status = await api("POST", `/api/shares/${this.check.rootId}/validate`, { deep: this.check.mode !== "quick",
                                                                                                  visual: this.check.mode === "visual" });
        this.pollCheck();
      } catch (e) { this.check.error = e.message; }
    },
    async cancelCheck() { try { await api("POST", "/api/validate/cancel"); } catch (_) { /* ignoruj */ } },
    pollCheck() {
      clearTimeout(this._checkTimer);
      const tick = async () => {
        try { this.check.status = await api("GET", "/api/validate/status"); } catch (_) { /* spróbuj ponownie */ }
        if (this.check.status && this.check.status.running) { this._checkTimer = setTimeout(tick, 600); return; }
        const st = this.check.status || {};
        if (st.error) this.check.error = "Sprawdzanie nie powiodło się: " + st.error;
        if (st.root_id === this.check.rootId && !st.cancelled) {
          const r = await api("GET", `/api/shares/${this.check.rootId}/validation`);
          this.check.result = r.result;
          this.check.changed = r.changed_file_ids || [];
        }
        this.loadShares();
      };
      this._checkTimer = setTimeout(tick, 400);
    },
    checkGroup(name) {
      const pr = (this.check.result && this.check.result.problems) || [];
      if (name === "renamed") return pr.filter((p) => p.candidate);
      if (name === "not_in_archive") return pr.filter((p) => p.kind === "not_in_archive");
      return pr.filter((p) => !p.candidate && p.kind !== "not_in_archive");
    },
    checkChanged(id) { return (this.check.changed || []).includes(id); },
    async refreshCheckChanged() {
      try {
        const r = await api("GET", `/api/shares/${this.check.rootId}/validation`);
        this.check.changed = r.changed_file_ids || [];
      } catch (_) { /* nic */ }
    },
    checkExtras() {
      return ((this.check.result && this.check.result.extras) || []).filter((e) => !e.matched_file_id);
    },
    baseName(p) { return (p || "").split(/[\\/]/).pop(); },
    async checkRelink() {
      const ids = this.checkGroup("renamed").map((p) => p.file_id);
      try {
        const r = await api("POST", `/api/shares/${this.check.rootId}/validation/relink`, { file_ids: ids });
        this.check.result = r.result;
        this.notify(`Przyjęto nowe nazwy: ${r.relinked}.`);
        await this.afterCheckFix();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async checkFixDates() {
      const ids = this.check.result.dates.map((d) => d.file_id);
      try {
        const r = await api("POST", `/api/shares/${this.check.rootId}/validation/fix-dates`, { file_ids: ids });
        this.check.result = r.result;
        this.notify(`Poprawiono daty: ${r.fixed}.`);
        await this.afterCheckFix();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async checkUseOriginals() {
      const ids = this.checkGroup("broken").filter((p) => p.kind === "visual").map((p) => p.file_id);
      if (!ids.length) return;
      if (!confirm(`Zastąpić ${ids.length} wyników oryginałami?\n\nDo archiwum trafią oryginały bez zmian; wynik ` +
                   "z niezgodnym obrazem zostanie usunięty z folderu docelowego dopiero po udanej kopii. Oryginałów nic nie zmienia.")) return;
      try {
        const r = await api("POST", "/api/queue/add", { file_ids: ids, kind: "copy", force: true });
        this.notify(`Do skopiowania: ${r.added}. Uruchom kolejkę, potem „Sprawdź ponownie”.`);
        await this.pollQueue();
        await this.refreshCheckChanged();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async checkRecopy() {
      const ids = this.checkGroup("broken").filter((p) => p.job_kind === "copy").map((p) => p.file_id);
      if (!ids.length) return;
      if (!confirm(`Skopiować ${ids.length} oryginałów do archiwum jeszcze raz?\n\nUszkodzona kopia w folderze docelowym ` +
                   "zostanie zastąpiona. Oryginały nie są ruszane.")) return;
      try {
        const r = await api("POST", "/api/queue/add", { file_ids: ids, kind: "copy", force: true });
        this.notify(`Do skopiowania: ${r.added}. Uruchom kolejkę, potem „Sprawdź ponownie”.`);
        await this.pollQueue();
        await this.refreshCheckChanged();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async checkReencode() {
      const ids = this.checkGroup("broken").filter((p) => p.job_kind === "encode").map((p) => p.file_id);
      if (!ids.length) return;
      if (!confirm(`Dodać ${ids.length} nagrań do kolejki kompresji jeszcze raz?\n\nOryginały nie są ruszane. Po kodowaniu uruchom sprawdzanie ponownie.`)) return;
      try {
        const r = await api("POST", "/api/queue/add", { file_ids: ids, kind: "encode", force: true });
        this.notify(`Dodano do kolejki: ${r.added}. Po zakodowaniu kliknij „Sprawdź ponownie”.`);
        await this.pollQueue();
        await this.refreshCheckChanged();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async checkToFinish() {
      const s = this.shares.find((x) => x.id === this.check.rootId);
      this.closeCheck();
      if (s) await this.openFinish(s);
    },
    async afterCheckFix() {
      await this.loadShares();
      if (this.rootId === this.check.rootId) {
        this.files = await api("GET", "/api/files?root_id=" + this.rootId);
        if (this.tab === "archive") await this.loadArchive();
      }
    },

    // ---------------------------------------------------------------- okno „Dokończ archiwum” (zawsze cały udział)
    async openFinish(share) {
      if (!share) return;
      this.finish = { open: true, rootId: share.id, path: share.path, data: null, error: "",
                      includePending: false, includeExtras: true, startQueue: true, busy: false };
      try {
        this.finish.data = await api("GET", `/api/archive/${share.id}/preview`);
      } catch (e) { this.finish.error = e.message; }
    },
    closeFinish() { this.finish.open = false; },
    finishCount() {
      const d = this.finish.data;
      if (!d) return 0;
      return d.copy.length + d.move.length + d.verify.length + (this.finish.includePending ? d.pending.length : 0)
        + this.finishExtrasCount();
    },
    finishExtrasCount() {
      const x = this.finish.data && this.finish.data.extras;
      if (!x || !this.finish.includeExtras || this.finish.data.extras_running) return 0;
      return x.to_copy.length + x.missing_dirs.length;
    },
    async pollExtras() {
      clearTimeout(this._extrasTimer);
      try { this.extrasCopy = await api("GET", "/api/extras/status"); } catch (_) { /* spróbuj ponownie */ }
      if (!this.extrasCopy.errors) this.extrasCopy.errors = [];
      if (this.extrasCopy.running) { this._extrasTimer = setTimeout(() => this.pollExtras(), 1000); return; }
      if (this._extrasWatching) {
        this._extrasWatching = false;
        const e = this.extrasCopy;
        this.notify(e.error ? "Pozostałe pliki: " + e.error
          : `Pozostałe pliki: skopiowano ${e.files_done} z ${e.files_total}` + (e.errors.length ? `, błędy: ${e.errors.length}` : "") + ".",
          (e.error || e.errors.length) ? "warn" : "ok");
        this.loadShares();
      }
    },
    async cancelExtras() { try { await api("POST", "/api/extras/cancel"); } catch (_) { /* ignoruj */ } },
    async finishGoArchive() {
      const s = this.shares.find((x) => x.id === this.finish.rootId) || this.roots.find((x) => x.id === this.finish.rootId);
      this.closeFinish();
      if (s) await this.openShare(s, "archive");
    },
    async confirmFinish() {
      const f = this.finish;
      if (!f.data || f.busy) return;
      f.busy = true;
      try {
        const r = await api("POST", `/api/archive/${f.rootId}/complete`,
                            { include_pending: f.includePending, expect_root: f.data.root,
                              include_extras: this.finishExtrasCount() > 0 });
        const added = r.copy + r.move + r.verify;
        if (r.extras || r.extras_dirs) { this._extrasWatching = true; this.pollExtras(); }
        if (added && f.startQueue && !this.queue.running) await api("POST", "/api/queue/start?root_id=" + f.rootId);
        this.closeFinish();
        await this.pollQueue();
        await this.loadShares();
        if (this.tab === "archive" && this.rootId === f.rootId) await this.loadArchive();
        const parts = [];
        if (added) parts.push(`do kolejki: ${r.copy} kopii, ${r.move} przeniesień, ${r.verify} weryfikacji` +
                              (f.startQueue ? " (kolejka działa)" : " (kolejka czeka na Start)"));
        if (r.extras || r.extras_dirs) parts.push(`pozostałe pliki: ${r.extras} kopiuję w tle`);
        this.notify(parts.length ? `${f.data.root}: ` + parts.join("; ") + "." : "Nie było nic do dodania.");
      } catch (e) { this.notify(e.message, "bad"); }
      finally { f.busy = false; }
    },
    async enqueueState(state, kind, force = false) {
      const ids = new Set(this.archIds(state));
      // nie this.files (może być jeszcze niewczytane albo z innego udziału) – pliki prosto z planu archiwum
      if (ids.size && !this.files.some((f) => ids.has(f.id))) this.files = await api("GET", "/api/files?root_id=" + this.rootId);
      await this.enqueue(this.files.filter((f) => ids.has(f.id)), kind, force);
      await this.loadArchive();
    },
    async writeReport() {
      try {
        const r = await api("POST", `/api/archive/${this.rootId}/write-report`);
        this.notify("Zapisano raport: " + r.path);
      } catch (e) { this.notify(e.message, "bad"); }
    },
    stateIcon(st) {
      return { done: "✓", progress: "⧗", todo: "→", attention: "!", pending: "…" }[st.group] || "";
    },
    currentTag(c) {
      c = c || this.queue.current;
      if (!c) return "";
      if (c.kind === "sample") return "PRÓBKA";
      if (c.kind === "copy") return "KOPIOWANIE";
      if (c.kind === "move") return "PRZENOSZENIE";
      if (c.phase === "verify-source") return "SPRAWDZAM AUDIO ORYGINAŁU";
      if (c.phase === "audio-repair") return "NAPRAWIAM DŹWIĘK";
      if (c.phase === "visual") return "PORÓWNUJĘ OBRAZ";
      return c.phase === "verify" ? "WERYFIKACJA" : "KODOWANIE";
    },

    async verifyUnverified() {
      try {
        const r = await api("POST", "/api/queue/verify-unverified" + (this.queueScoped() ? "?root_id=" + this.rootId : ""));
        await this.pollQueue();
        this.notify(`Dodano weryfikację: ${r.added}` + (this.queue.running ? "" : ". Kliknij Start."));
      } catch (e) { this.notify(e.message, "bad"); }
    },

    queuedShown() { return (this.queue.jobs || []).filter((j) => j.status === "queued").length; },

    settingHint() {
      const c = this.queue.containers && this.queue.containers[this.settingsForm.container];
      const v = this.queue.verify_modes && this.queue.verify_modes[this.settingsForm.verify_mode];
      return [c && c.description, v && ("Weryfikacja: " + v.description.charAt(0).toLowerCase() + v.description.slice(1))]
        .filter(Boolean).join(". ") + ".";
    },

    queueStats(scoped = false) {
      const st = scoped ? this.qs() : this.queue.stats;
      const c = (st && st.counts) || {};
      const other = (st && st.queued_other) || 0;  // kopie/przeniesienia/weryfikacje
      return { queued: (c.queued || 0) + other, encodes: c.queued || 0, other,
               running: c.running || 0, done: c.done || 0, failed: c.failed || 0 };
    },
    queueActiveCount() {
      return (this.queue.queued_total_all || 0) + (this.queue.currents || []).length;
    },
    // widok Kolejki: wszystkie udziały albo tylko bieżący (z górnego paska)
    queueScoped() {
      return this.queueScope === "current" && !!this.rootId && this.queue.scope_root_id === this.rootId;
    },
    qs() { return (this.queueScoped() ? this.queue.scope_stats : this.queue.stats) || {}; },
    async setQueueScope(scope) {
      this.queueScope = scope;
      try { localStorage.setItem("gyvt.queueScope", scope); } catch (_) { /* ignoruj */ }
      await this.pollQueue();
    },
    rootLabel(id) {
      const r = this.roots.find((x) => x.id === id);
      if (!r) return "";
      const parts = r.path.replace(/[\\/]+$/, "").split(/[\\/]/);
      return parts[parts.length - 1] || r.path;
    },
    suffixExample() {
      const ext = this.settingsForm.container === "mkv" ? "mkv" : "mp4";
      return `klip.DVR.mp4 → klip.DVR${this.settingsForm.name_suffix || ""}.${ext}`;
    },
    async cancelPower() {
      try { await api("POST", "/api/power/cancel"); await this.pollQueue(); this.notify("Anulowano."); }
      catch (e) { this.notify(e.message, "bad"); }
    },
    calibrationText() {
      const c = this.queue.calibration;
      if (!c) return "";
      const names = { "720": "720p", "1080": "1080p", "1440": "1440p", "2160": "4K", max: "powyżej 4K" };
      const done = Object.entries(c.buckets || {}).map(([b, v]) => `${names[b] || b} (${v.n} plików)`);
      if (done.length) return `Szacunki skalibrowane na Twoich wynikach (${c.encoder}, ${this.qualityLabel(c.quality)}): ${done.join(", ")}. Reszta – z tabeli.`;
      return `Szacunki z tabeli – po ${c.min_samples} zakodowanych plikach w danej rozdzielczości aplikacja przełączy się na Twoje realne wyniki.`;
    },

    async startQueue() {
      try {
        await api("POST", "/api/queue/start" + (this.queueScoped() ? "?root_id=" + this.rootId : ""));
        await this.pollQueue();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async queueAction(action) {
      try { await api("POST", "/api/queue/" + action); await this.pollQueue(); }
      catch (e) { this.notify(e.message, "bad"); }
    },

    async enqueue(list, kind, force = false) {
      // kopia bez zmian działa też dla plików, których ffprobe nie odczytał
      const ids = list.filter((f) => kind === "copy" || f.probe_ok).map((f) => f.id);
      if (!ids.length) {
        this.notify("Nic nie dodano – te pliki nie nadają się do tej operacji (np. nieczytelne dla ffprobe).", "bad");
        return;
      }
      try {
        const r = await api("POST", "/api/queue/add", { file_ids: ids, kind, force });
        await this.pollQueue();
        if (kind === "sample") {
          this.notify("Próbka dodana – wynik pojawi się w szczegółach pliku.");
        } else {
          this.notify(`Dodano do kolejki: ${r.added}` + (r.skipped ? ` (pominięto ${r.skipped}: już w kolejce lub zakodowane)` : "") +
            (this.queue.running ? "" : ". Uruchom kolejkę w zakładce Kolejka."));
        }
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async saveSettings() {
      try {
        const s = await api("PUT", "/api/settings", this.settingsForm);
        this.settingsForm = { ...s, parallel: String(s.parallel) };
        await this.pollQueue();
      } catch (e) { this.notify(e.message, "bad"); }
    },

    encoderOptions() {
      const diag = this.diag.result && this.diag.result.encoders;
      if (diag && diag.length) return diag.filter((e) => e.compiled);
      return FALLBACK_ENCODERS;
    },

    async jobAction(j, action) {
      if (action === "remove" && j.status === "running" &&
          !confirm("Przerwać kodowanie tego pliku i usunąć go z kolejki? Niedokończony wynik zostanie skasowany.")) return;
      try {
        if (action === "retry") await api("POST", `/api/queue/jobs/${j.id}/retry`);
        else await api("DELETE", `/api/queue/jobs/${j.id}`);
        await this.pollQueue();
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async showLog(j) {
      this.logView = { open: true, data: null };
      try { this.logView.data = await api("GET", `/api/queue/jobs/${j.id}/log`); }
      catch (e) { this.logView.data = { log_tail: e.message }; }
      // właściwy powód jest na końcu logu
      this.$nextTick(() => { const el = document.querySelector(".log-pre"); if (el) el.scrollTop = el.scrollHeight; });
    },
    async copyLog() {
      const d = this.logView.data;
      if (!d) return;
      const text = `${d.rel_path}\n${d.error || ""}\n\n${d.log_tail || ""}`;
      try { await navigator.clipboard.writeText(text); this.notify("Skopiowano log do schowka."); }
      catch (_) { this.notify("Nie udało się skopiować – zaznacz tekst ręcznie.", "warn"); }
    },
    async copyUnchanged(j) {
      try {
        const r = await api("POST", "/api/queue/add", { file_ids: [j.file_id], kind: "copy" });
        await this.pollQueue();
        this.notify(r.added ? "Oryginał trafi do archiwum bez zmian." : "Ten plik już jest kopiowany albo skopiowany.");
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async forgetMissing() {
      if (!confirm("Usunąć z listy nagrania, których oryginału nie ma już na dysku?\n\n" +
                   "To zmienia tylko listę w aplikacji (jak ponowny skan). Żaden plik na dysku nie zostanie ruszony.")) return;
      try {
        const r = await api("POST", `/api/shares/${this.rootId}/forget-missing`);
        this.notify(r.removed ? `Usunięto z listy: ${r.removed} (${r.files.join(", ")})`
                              : "Wszystkie oryginały są na dysku – nic nie usunięto z listy.", r.removed ? "" : "bad");
        this.files = await api("GET", "/api/files?root_id=" + this.rootId);
        await this.loadArchive();
        this.loadShares();
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async fixNoGain(share) {
      let files = [];
      try { files = (await api("GET", `/api/shares/${share.id}/no-gain`)).files || []; }
      catch (e) { return this.notify(e.message, "bad"); }
      if (!files.length) { this.notify("Nie ma takich plików."); return this.loadShares(); }
      const extra = files.reduce((a, f) => a + (f.out_size - f.size), 0);
      const list = files.slice(0, 12).map((f) => `• ${f.rel_path}  (${this.fmtBytes(f.size)} → ${this.fmtBytes(f.out_size)})`).join("\n");
      if (!confirm(`${share.path}\n\n${files.length} plików po kompresji jest większych albo prawie takich jak oryginał ` +
                   `(razem ${extra >= 0 ? "+" : "−"}${this.fmtBytes(Math.abs(extra))}).\n\n${list}${files.length > 12 ? `\n… i ${files.length - 12} więcej` : ""}\n\n` +
                   "Do archiwum trafi kopia oryginału bez zmian. Wynik kompresji zostanie usunięty z folderu docelowego " +
                   "dopiero po udanej kopii. Oryginałów nic nie zmienia.")) return;
      try {
        const r = await api("POST", `/api/shares/${share.id}/no-gain`);
        await this.pollQueue();
        this.loadShares();
        this.notify(`Do skopiowania: ${r.added}` + (this.queue.running ? "" : ". Uruchom kolejkę w zakładce Kolejka."));
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async copyFailed() {
      const scoped = this.queueScoped();
      if (!confirm("Skopiować do archiwum bez zmian oryginały, których kompresja się nie udała" +
                   (scoped ? " (w tym udziale)" : " (we wszystkich udziałach)") + "?\n\n" +
                   "Archiwum dostanie oryginał zamiast wersji po kompresji. „Ponów wszystkie nieudane” będzie je potem pomijać.")) return;
      try {
        const r = await api("POST", "/api/queue/copy-failed" + (scoped ? "?root_id=" + this.rootId : ""));
        await this.pollQueue();
        this.notify(`Do skopiowania bez zmian: ${r.added}` + (this.queue.running ? "" : ". Kliknij Start."));
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async retryCpuNoGain() {
      try {
        const r = await api("POST", "/api/queue/retry-cpu-no-gain" + (this.queueScoped() ? "?root_id=" + this.rootId : ""));
        await this.pollQueue();
        this.notify(`Ponownie w kolejce: ${r.added}` + (this.queue.running ? "" : ". Kliknij Start."));
      } catch (e) { this.notify(e.message, "bad"); }
    },
    async retryFailed() {
      try {
        const r = await api("POST", "/api/queue/retry-failed");
        await this.pollQueue();
        this.notify(`Ponownie w kolejce: ${r.retried}` + (this.queue.running ? "" : ". Kliknij Start."));
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async clearFinished() {
      try { await api("POST", "/api/queue/clear"); await this.pollQueue(); }
      catch (e) { this.notify(e.message, "bad"); }
    },

    async openSample(fileId, which) {
      try {
        const r = await api("GET", "/api/samples/" + fileId);
        const path = r[which];
        if (!path) { this.notify("Nie znaleziono pliku próbki – zrób próbkę ponownie.", "warn"); return; }
        await this.openFileExternally(path);
      } catch (e) { this.notify(e.message, "bad"); }
    },

    async openFileExternally(path) {
      try { await api("POST", "/api/open-file?path=" + encodeURIComponent(path)); }
      catch (e) { this.notify(e.message, "bad"); }
    },

    estSize(f) {
      if (f.status === "done" && f.job_out_size) return f.job_out_size;
      return f.sample_est_size || f.est_size || null;
    },
    estSaving(f) {
      const est = this.estSize(f);
      if (est == null || !f.size) return f.est_saving;
      if (f.recommendation === "skip" && f.status !== "done" && !f.sample_est_size) return f.est_saving;
      return 1 - est / f.size;
    },
    sumEst(list) { return list.reduce((a, f) => a + (this.estSize(f) || f.size || 0), 0); },

    _live(fileId) {
      const c = (this.queue.currents || []).find((x) => x.file_id === fileId && x.kind !== "sample");
      if (!c || ["copy", "move"].includes(c.kind)) return null;
      return `${(c.phase || "").startsWith("verify") ? "Weryfikacja" : "Kodowanie"} ${Math.floor((c.progress || 0) * 100)}%`;
    },
    jobLabel(f) {
      const live = this._live(f.id);
      if (live) return live;
      if (f.status === "done") {
        if (f.verify_status === "passed") return "Gotowy ✓";
        if (f.verify_status === "failed") return "Weryfikacja ✗";
        return "Do weryfikacji";
      }
      if (f.archive_kind === "copy" && f.archive_status === "done") return "Skopiowany ✓";
      if (f.archive_kind === "copy" && ["queued", "running"].includes(f.archive_status)) return "Do skopiowania";
      if (f.status === "failed" && f.verify_status === "failed") return "Weryfikacja ✗";
      if (f.status === "cancelled" && isNoGain(f.job_error)) return "Bez zysku";
      if (f.status === "cancelled" && isVisualFail(f.job_error)) return "Obraz niezgodny";
      return JOB_LABELS[f.status] || "";
    },
    jobClass(f) {
      if (this._live(f.id)) return "job-running";
      if (f.status === "done") return f.verify_status === "passed" ? "job-done" : (f.verify_status === "failed" ? "job-failed" : "job-unverified");
      if (f.archive_kind === "copy" && f.archive_status === "done") return "job-done";
      if (f.archive_kind === "copy" && ["queued", "running"].includes(f.archive_status)) return "job-queued";
      return "job-" + f.status;
    },
    jobStatusLabel(j) {
      if (j.status === "running") {
        const c = (this.queue.currents || []).find((x) => x.job_id === j.id);
        if (!c) return "Start…";
        const what = { sample: "Próbka", copy: "Kopiowanie", move: "Przenoszenie" }[j.kind] ||
          ((c.phase || "").startsWith("verify") ? "Weryfikacja" : "Kodowanie");
        return `${what} ${Math.floor((c.progress || 0) * 100)}%`;
      }
      if (j.status === "done") {
        if (j.kind === "sample") return "Gotowa";
        if (j.kind === "verify") return "Zweryfikowany ✓";
        if (j.kind === "copy") return "Skopiowany ✓";
        if (j.kind === "move") return "Przeniesiony ✓";
        return j.verify_status === "passed" ? "Gotowy ✓" : (j.verify_status === "failed" ? "Weryfikacja ✗" : "Do weryfikacji");
      }
      if (j.status === "cancelled" && isNoGain(j.error)) return "Bez zysku";
      if (j.status === "cancelled" && isVisualFail(j.error)) return "Obraz niezgodny → kopia";
      return JOB_LABELS[j.status] || j.status;
    },
    jobRowClass(j) {
      if (j.status === "done" && j.kind === "encode" && j.verify_status !== "passed")
        return j.verify_status === "failed" ? "job-failed" : "job-unverified";
      return "job-" + j.status;
    },
    jobSaving(j) {
      if (j.status !== "done" || !j.source_size) return null;
      if (j.kind === "copy") return null;
      if (j.kind === "encode" && j.out_size) return 1 - j.out_size / j.source_size;
      if (j.kind === "sample" && j.sample_est_size) return 1 - j.sample_est_size / j.source_size;
      return null;
    },
    qualityLabel(key) {
      const q = this.queue.qualities && this.queue.qualities[key];
      return q ? q.label : (key || "");
    },

    // ---------------------------------------------------------------- diagnostyka
    openDiag() {
      this.tab = "diag";
      this.loadBackups();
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
    checkExtras() {
      return ((this.check.result && this.check.result.extras) || []).filter((e) => !e.matched_file_id);
    },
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
    nf2(v) { return v == null ? "" : nf2f.format(v); },
    fmtEta(s) {
      if (s == null || isNaN(s)) return "";
      s = Math.max(0, Math.round(s));
      const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
      if (d) return `${d} d ${h} h`;
      if (h) return `${h} h ${m} min`;
      if (m) return `${m} min ${s % 60} s`;
      return `${s} s`;
    },
    fmtHours(s) {
      if (!s) return "0 h";
      if (s < 3600) return this.fmtEta(s);
      const h = s / 3600;
      return h >= 10 ? nf0.format(Math.round(h)) + " h" : nf1.format(h) + " h";
    },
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
