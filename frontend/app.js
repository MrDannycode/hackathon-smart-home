/**
 * Network-agnostic Alpine.js controller for SeniorCare Guard Kiosk & Mobile UI.
 * Uses relative /api/... paths and derives ws:/wss: dynamically from window.location.
 */
const SCHEDULE_STORAGE_KEY = "seniorcare_schedule_v1";
const CONFIRMATIONS_STORAGE_KEY = "seniorcare_confirmations_v1";
const CLOCK_STORAGE_KEY = "seniorcare_clock_v1";
const DELETED_SNAPSHOTS_STORAGE_KEY = "seniorcare_deleted_snapshots_v1";
const DISMISSED_MISSED_STORAGE_KEY = "seniorcare_dismissed_missed_v1";

const DEFAULT_SCHEDULE = [
  {
    id: "sched_wake_morning",
    startTime: "07:30",
    endTime: "08:30",
    title: "Verificare Trezire (Mișcare PIR)",
    type: "wake",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_pill_morning",
    startTime: "08:00",
    endTime: "08:30",
    title: "Pastile Dimineață",
    type: "pill",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_pill_noon",
    startTime: "13:30",
    endTime: "14:00",
    title: "Pastile Prânz",
    type: "pill",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_pill_evening",
    startTime: "20:00",
    endTime: "20:30",
    title: "Pastile Seară",
    type: "pill",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
];

function smartHomeApp() {
  return {
    // Navigation & UI state
    activeTab: "dashboard",
    clockText: "--:--",
    nowMs: Date.now(),
    toastMessage: "",
    toastTimer: null,
    lightboxSnapshot: null,
    lightboxFilename: null,
    confirmDeleteFilename: null,
    deleteBusy: false,
    logsDrawerOpen: false,
    snapBusy: false,
    simBusy: false,

    // Admin Time Source settings (System Time vs. Admin Custom Time)
    clockMode: "system", // "system" | "custom"
    customClockDay: 0, // 0=Luni .. 6=Duminică
    customClockTime: "08:15",

    // Elderly care state & alerts
    lastMotionAt: Date.now(),
    sosActive: false,
    noMotionAlarmActive: false,
    missedPillAlert: false,
    missedPillWindowId: null,
    missedPillWindowLabel: "08:00 – 08:30",
    dismissedMissedByDay: {},
    loggedMissedKeys: [],
    rfidState: "waiting", // "waiting" | "authorized" | "unauthorized"
    rfidStatusText: "Așteptare Scanare",
    localAlerts: [],
    suppressedBackendEventIds: [],
    deletedSnapshots: [],

    // Admin Mode state (unlocked via RFID Key/Card scan OR Admin PIN 1234)
    adminUnlocked: false,
    adminPinInput: "",
    adminPinError: "",

    // 24h & Weekly Schedule state (persisted in localStorage)
    weekdays: [
      { idx: 0, short: "L", name: "Luni" },
      { idx: 1, short: "Ma", name: "Marți" },
      { idx: 2, short: "Mi", name: "Miercuri" },
      { idx: 3, short: "J", name: "Joi" },
      { idx: 4, short: "V", name: "Vineri" },
      { idx: 5, short: "S", name: "Sâmbătă" },
      { idx: 6, short: "D", name: "Duminică" },
    ],
    selectedWeekday: 0,
    scheduleItems: [],
    confirmationsByDate: {},
    editingScheduleId: null,
    scheduleForm: {
      startTime: "09:00",
      endTime: "09:30",
      title: "",
      type: "pill",
      days: [0, 1, 2, 3, 4, 5, 6],
    },
    scheduleFormError: "",

    // Sleep Mode & 5-second Single-Face Gaze Wake-Up with Gradual Decay
    sleepMode: false,
    gazeActive: false,
    gazeSimulated: false,
    gazeElapsedMs: 0,
    gazeTickTimer: null,
    gazeLastFaceCount: 0,
    gazeBlockedReason: null, // null | "dark" | "uniform" | "stale" | "multi" | "offcenter"
    gazeDetectorMode: "Presence Heuristic",
    gazeFaceDetector: null,
    gazeCanvas: null,
    gazeCtx: null,
    gazePrevChecksum: null,
    gazeStaleTicks: 0,
    gazePrevCenterFrame: null,
    gazeStaticCenterTicks: 0,
    gazeDetectingFrame: false,

    // Auth & Connection state
    authChecked: false,
    authenticated: false,
    remotePinEnabled: false,
    isLocalClient: true,
    pinInput: "",
    pinError: "",
    pinBusy: false,

    wsConnected: false,
    ws: null,
    wsReconnectTimer: null,
    videoStreamKey: Date.now(),

    // System state synced from backend SystemSnapshot
    mode: "home",
    alarmActive: false,
    hardwareMode: "simulation",
    cameraBackend: "synthetic",
    sensors: {
      temperature: 0.0,
      humidity: 0.0,
      gas_level: 0.0,
      motion_detected: false,
      door_open: false,
    },
    devices: {
      living_light: false,
      hallway_light: false,
      fan_relay: false,
      door_lock: true,
    },
    rules: [],
    backendEvents: [],

    deviceMeta: [
      { id: "living_light", label: "Lumină Cameră", zone: "Salon / Zi", icon: "bulb" },
      { id: "hallway_light", label: "Lumină Hol", zone: "Hol Noapte", icon: "lamp" },
      { id: "fan_relay", label: "Ventilație", zone: "Gaz & Aer", icon: "fan" },
      { id: "door_lock", label: "Încuietoare", zone: "Acces RFID", icon: "lock" },
    ],

    ruleContextMap: {
      auto_fan_high_temp: {
        title: "Prag risc termic & ventilație",
        desc: "Pornește ventilația automat dacă temperatura depășește pragul de confort.",
      },
      away_motion_alarm: {
        title: "Alertă mișcare (Supraveghere)",
        desc: "Declanșează alertă și captură foto la mișcare neobișnuită.",
      },
      away_door_alarm: {
        title: "Alertă deschidere ușă / ieșire",
        desc: "Alertă critică la deschiderea ușii.",
      },
      gas_leak_alert: {
        title: "Prag alertă gaz aragaz",
        desc: "Activează ventilația și alerta critică la scurgere de gaz.",
      },
      night_hallway_motion: {
        title: "Lumină hol automată (Noapte)",
        desc: "Aprinde lumina de hol la detecție PIR pe timp de noapte.",
      },
    },

    async init() {
      this.customClockDay = this.realWeekdayIdx();
      this.loadLocalStorageState();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      if (typeof window.FaceDetector === "function") {
        try {
          this.gazeFaceDetector = new window.FaceDetector({ fastMode: true, maxDetectedFaces: 3 });
          this.gazeDetectorMode = "FaceDetector";
        } catch (_) {
          this.gazeFaceDetector = null;
        }
      }
      this.updateClock();
      setInterval(() => this.updateClock(), 1000);
      await this.checkAuthAndConnect();
    },

    realWeekdayIdx() {
      // JS getDay(): 0=Sun..6=Sat -> map to 0=Mon..6=Sun
      const d = new Date().getDay();
      return d === 0 ? 6 : d - 1;
    },

    realTodayKey() {
      const now = new Date();
      const y = now.getFullYear();
      const m = String(now.getMonth() + 1).padStart(2, "0");
      const d = String(now.getDate()).padStart(2, "0");
      return `${y}-${m}-${d}`;
    },

    loadLocalStorageState() {
      try {
        const rawSched = localStorage.getItem(SCHEDULE_STORAGE_KEY);
        if (rawSched) {
          const parsed = JSON.parse(rawSched);
          if (Array.isArray(parsed) && parsed.length > 0) {
            this.scheduleItems = parsed;
          }
        }
      } catch (_) {}
      if (!Array.isArray(this.scheduleItems) || this.scheduleItems.length === 0) {
        this.scheduleItems = DEFAULT_SCHEDULE.map((item) => ({ ...item, days: [...item.days] }));
        this.saveScheduleStorage();
      }

      try {
        const rawConf = localStorage.getItem(CONFIRMATIONS_STORAGE_KEY);
        if (rawConf) {
          const parsedConf = JSON.parse(rawConf);
          if (parsedConf && typeof parsedConf === "object") {
            this.confirmationsByDate = parsedConf;
          }
        }
      } catch (_) {
        this.confirmationsByDate = {};
      }

      try {
        const rawClock = localStorage.getItem(CLOCK_STORAGE_KEY);
        if (rawClock) {
          const c = JSON.parse(rawClock);
          if (c && (c.mode === "system" || c.mode === "custom")) {
            this.clockMode = c.mode;
            if (typeof c.customDay === "number" && c.customDay >= 0 && c.customDay <= 6) {
              this.customClockDay = c.customDay;
            }
            if (typeof c.customTime === "string" && /^\d{2}:\d{2}$/.test(c.customTime)) {
              this.customClockTime = c.customTime;
            }
          }
        }
      } catch (_) {}

      try {
        const rawDeleted = localStorage.getItem(DELETED_SNAPSHOTS_STORAGE_KEY);
        if (rawDeleted) {
          const arr = JSON.parse(rawDeleted);
          if (Array.isArray(arr)) this.deletedSnapshots = arr;
        }
      } catch (_) {}

      try {
        const rawDismissed = localStorage.getItem(DISMISSED_MISSED_STORAGE_KEY);
        if (rawDismissed) {
          const obj = JSON.parse(rawDismissed);
          if (obj && typeof obj === "object") this.dismissedMissedByDay = obj;
        }
      } catch (_) {}
    },

    saveScheduleStorage() {
      try {
        localStorage.setItem(SCHEDULE_STORAGE_KEY, JSON.stringify(this.scheduleItems));
      } catch (_) {}
    },

    saveConfirmationsStorage() {
      try {
        localStorage.setItem(CONFIRMATIONS_STORAGE_KEY, JSON.stringify(this.confirmationsByDate));
      } catch (_) {}
    },

    saveClockStorage() {
      try {
        localStorage.setItem(
          CLOCK_STORAGE_KEY,
          JSON.stringify({
            mode: this.clockMode,
            customDay: this.customClockDay,
            customTime: this.customClockTime,
          })
        );
      } catch (_) {}
    },

    saveDeletedSnapshotsStorage() {
      try {
        localStorage.setItem(
          DELETED_SNAPSHOTS_STORAGE_KEY,
          JSON.stringify(this.deletedSnapshots.slice(-200))
        );
      } catch (_) {}
    },

    saveDismissedMissedStorage() {
      try {
        localStorage.setItem(
          DISMISSED_MISSED_STORAGE_KEY,
          JSON.stringify(this.dismissedMissedByDay)
        );
      } catch (_) {}
    },

    // --- Effective Clock (System Time vs. Admin Custom Time) ---
    get effectiveWeekdayIdx() {
      return this.clockMode === "custom" ? Number(this.customClockDay) : this.realWeekdayIdx();
    },

    get effectiveHHMM() {
      if (this.clockMode === "custom" && /^\d{2}:\d{2}$/.test(this.customClockTime)) {
        return this.customClockTime;
      }
      const now = new Date(this.nowMs);
      return `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
    },

    get effectiveDayKey() {
      if (this.clockMode === "custom") {
        return `custom-day-${this.effectiveWeekdayIdx}`;
      }
      return this.realTodayKey();
    },

    get effectiveDayShort() {
      const day = this.weekdays[this.effectiveWeekdayIdx];
      return day ? day.short : "";
    },

    get effectiveDayName() {
      const day = this.weekdays[this.effectiveWeekdayIdx];
      return day ? day.name : "";
    },

    setClockMode(mode) {
      if (!this.adminUnlocked) return;
      this.clockMode = mode === "custom" ? "custom" : "system";
      this.saveClockStorage();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
      this.showToast(
        this.clockMode === "custom"
          ? `Ceas Admin activ: ${this.effectiveDayName} ${this.effectiveHHMM}`
          : "Timpul Sistemului (Real-Time) activ"
      );
    },

    applyCustomClockChange() {
      if (!this.adminUnlocked) return;
      if (this.clockMode !== "custom") {
        this.clockMode = "custom";
      }
      this.saveClockStorage();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
    },

    setCustomPreset(hhmm) {
      if (!this.adminUnlocked) return;
      this.customClockTime = hhmm;
      this.clockMode = "custom";
      this.saveClockStorage();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
      this.showToast(`Ceas Admin setat la ${this.effectiveDayName} ${hhmm}`);
    },

    switchTab(tab) {
      if (this.activeTab === tab) return;
      this.activeTab = tab;
      if (tab === "camera") {
        this.videoStreamKey = Date.now();
      }
    },

    updateClock() {
      const now = new Date();
      this.nowMs = now.getTime();
      if (this.clockMode === "custom") {
        this.clockText = this.effectiveHHMM;
      } else {
        this.clockText = now.toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
        });
      }
      this.evaluateScheduleAlerts();
    },

    // Camera stream in Cameră tab OR hidden Sleep Mode canvas analyzer (never Dashboard)
    get isCameraStreamActive() {
      return this.authenticated && this.activeTab === "camera" && !this.sleepMode;
    },

    get isSleepStreamActive() {
      return this.authenticated && this.sleepMode;
    },

    get videoFeedUrl() {
      if (!this.isCameraStreamActive) return "";
      return `/video_feed?v=${this.videoStreamKey}`;
    },

    get sleepFeedUrl() {
      if (!this.isSleepStreamActive) return "";
      return `/video_feed?v=${this.videoStreamKey}`;
    },

    // --- Events & Snapshot Gallery (Filtering out deleted snapshots) ---
    get events() {
      const filteredBackend = this.backendEvents.filter(
        (e) => !this.suppressedBackendEventIds.includes(e.id)
      );
      const combined = [...this.localAlerts, ...filteredBackend].map((ev) => {
        if (ev.snapshot_filename && this.deletedSnapshots.includes(ev.snapshot_filename)) {
          return { ...ev, snapshot_filename: null };
        }
        return ev;
      });
      combined.sort((a, b) => {
        const ta = new Date(a.timestamp || 0).getTime();
        const tb = new Date(b.timestamp || 0).getTime();
        return tb - ta;
      });
      return combined.slice(0, 60);
    },

    get snapshotGallery() {
      const seen = new Set();
      const items = [];
      for (const ev of this.events) {
        if (
          ev.snapshot_filename &&
          !this.deletedSnapshots.includes(ev.snapshot_filename) &&
          !seen.has(ev.snapshot_filename)
        ) {
          seen.add(ev.snapshot_filename);
          items.push(ev);
        }
      }
      return items.slice(0, 12);
    },

    get unackedCount() {
      return this.events.filter((e) => !e.acknowledged).length;
    },

    get latestEvent() {
      return this.events.length > 0 ? this.events[0] : null;
    },

    // --- Snapshot Open & Delete with Short Confirmation (Open to Anyone) ---
    openSnapshotLightbox(filename) {
      if (!filename || this.deletedSnapshots.includes(filename)) return;
      this.lightboxFilename = filename;
      this.lightboxSnapshot = this.snapshotUrl(filename);
      this.confirmDeleteFilename = null;
    },

    closeLightbox() {
      this.lightboxSnapshot = null;
      this.lightboxFilename = null;
      this.confirmDeleteFilename = null;
    },

    requestDeleteSnapshot(filename) {
      if (!filename) return;
      this.confirmDeleteFilename = filename;
    },

    cancelDeleteSnapshot() {
      this.confirmDeleteFilename = null;
    },

    async confirmDeleteSnapshot(filename) {
      if (!filename || this.deleteBusy) return;
      this.deleteBusy = true;
      try {
        const res = await fetch(`/api/snapshots/${encodeURIComponent(filename)}`, {
          method: "DELETE",
          credentials: "same-origin",
        });
        if (res.status === 401) {
          this.authenticated = false;
          this.disconnectWebSocket();
          return;
        }
      } catch (_) {
        // Proceed with local removal if backend doesn't expose DELETE route
      } finally {
        this.deleteBusy = false;
      }

      if (!this.deletedSnapshots.includes(filename)) {
        this.deletedSnapshots = [...this.deletedSnapshots, filename];
        this.saveDeletedSnapshotsStorage();
      }
      if (this.lightboxFilename === filename) {
        this.closeLightbox();
      }
      this.confirmDeleteFilename = null;
      this.showToast("Captură ștearsă");
    },

    // --- Distinct Critical Alarm vs. Family Notification Banner Logic ---
    get criticalBannerActive() {
      return (
        this.sosActive ||
        this.noMotionAlarmActive ||
        this.isGasHigh ||
        this.rfidState === "unauthorized" ||
        this.alarmActive
      );
    },

    get warningBannerActive() {
      if (this.criticalBannerActive) return false;
      return this.missedPillAlert || this.isTempHigh || this.isTempCold || this.isHumidityAlert;
    },

    get bannerActive() {
      return this.criticalBannerActive || this.warningBannerActive;
    },

    get bannerMessage() {
      if (this.sosActive) {
        return "SOS ALERTĂ FAMILIE — Intervenție imediată solicitată!";
      }
      if (this.isGasHigh) {
        return "ALARMĂ CRITICĂ GAZ — Scurgere detectată! Ventilație activată automat.";
      }
      if (this.noMotionAlarmActive) {
        return "ALARMĂ FAMILIE: Nicio mișcare detectată! Verificați starea persoanei.";
      }
      if (this.rfidState === "unauthorized") {
        return "ALERTĂ RFID RC522 — Card / Cheie necunoscută detectată la ușă!";
      }
      if (this.alarmActive) {
        return this.latestEvent ? this.latestEvent.message : "ALARMĂ CRITICĂ SECURITATE ACTIVĂ";
      }
      if (this.missedPillAlert) {
        return `Notificare Familie: Pastila din intervalul ${this.missedPillWindowLabel} nu a fost confirmată`;
      }
      if (this.isTempHigh || this.isTempCold || this.isHumidityAlert) {
        return `AVERTIZARE CONFORT TERMIC — Temp ${Number(this.sensors.temperature).toFixed(1)}°C / Umid ${Number(this.sensors.humidity).toFixed(0)}%`;
      }
      return "";
    },

    // --- Elapsed PIR Motion Timer ---
    get lastMotionElapsedLabel() {
      if (this.sensors.motion_detected) return "Acum";
      const diffSec = Math.max(0, Math.floor((this.nowMs - this.lastMotionAt) / 1000));
      if (diffSec < 60) return `${diffSec}s în urmă`;
      const mins = Math.floor(diffSec / 60);
      if (mins < 60) return `${mins} min în urmă`;
      const hrs = Math.floor(mins / 60);
      return `${hrs}h ${mins % 60}m în urmă`;
    },

    get isProlongedInactivity() {
      if (this.sensors.motion_detected) return false;
      return this.nowMs - this.lastMotionAt > 30 * 60 * 1000;
    },

    // --- Sensor Thresholds & Comfort Status ---
    getRuleThreshold(ruleId, fallback) {
      const found = this.rules.find((r) => r.id === ruleId);
      if (found && found.threshold !== null && found.threshold !== undefined) {
        return Number(found.threshold);
      }
      return fallback;
    },

    ruleTitle(rule) {
      return (this.ruleContextMap[rule.id] && this.ruleContextMap[rule.id].title) || rule.name;
    },

    ruleDescription(rule) {
      return (this.ruleContextMap[rule.id] && this.ruleContextMap[rule.id].desc) || rule.description;
    },

    get tempThreshold() {
      return this.getRuleThreshold("auto_fan_high_temp", 28.0);
    },

    get gasThreshold() {
      return this.getRuleThreshold("gas_leak_alert", 300.0);
    },

    get isTempHigh() {
      return Number(this.sensors.temperature) >= this.tempThreshold;
    },

    get isTempCold() {
      return Number(this.sensors.temperature) > 0 && Number(this.sensors.temperature) < 18.0;
    },

    get isHumidityAlert() {
      const h = Number(this.sensors.humidity);
      return h > 0 && (h < 30 || h > 70);
    },

    get isGasHigh() {
      return Number(this.sensors.gas_level) >= this.gasThreshold;
    },

    get tempBadgeText() {
      if (this.isTempHigh || this.isTempCold) return "Risc Termic";
      return "OK";
    },

    get humidityBadgeText() {
      const h = Number(this.sensors.humidity);
      if (h > 70) return "Umed";
      if (h > 0 && h < 30) return "Uscat";
      return "Optim";
    },

    get gasBadgeText() {
      const g = Number(this.sensors.gas_level);
      if (g >= this.gasThreshold) return "ALERTĂ GAZ";
      return "CURAT";
    },

    get tempPercent() {
      const val = Number(this.sensors.temperature);
      return Math.max(6, Math.min(100, Math.round((val / 45) * 100)));
    },

    get humidityPercent() {
      const val = Number(this.sensors.humidity);
      return Math.max(6, Math.min(100, Math.round(val)));
    },

    get gasPercent() {
      const val = Number(this.sensors.gas_level);
      const maxScale = Math.max(500, this.gasThreshold * 1.4);
      return Math.max(6, Math.min(100, Math.round((val / maxScale) * 100)));
    },

    // --- Time-Aware Daily & Weekly Schedule Computations ---
    get todaySchedule() {
      return this.scheduleForDay(this.effectiveWeekdayIdx);
    },

    scheduleForDay(dayIdx) {
      return this.scheduleItems
        .filter((item) => Array.isArray(item.days) && item.days.includes(dayIdx))
        .slice()
        .sort((a, b) => String(a.startTime).localeCompare(String(b.startTime)));
    },

    isConfirmedToday(itemId) {
      const dayMap = this.confirmationsByDate[this.effectiveDayKey] || {};
      return Boolean(dayMap[itemId]);
    },

    get confirmedTodayCount() {
      return this.todaySchedule.filter((item) => this.isConfirmedToday(item.id)).length;
    },

    get todayWakeItem() {
      return this.todaySchedule.find((item) => item.type === "wake") || null;
    },

    get wakeCheckStatusText() {
      if (this.noMotionAlarmActive) return "Trezire PIR: Fără mișcare!";
      if (this.todayWakeItem && this.isConfirmedToday(this.todayWakeItem.id)) {
        return "Trezire PIR: Confirmată";
      }
      if (this.sensors.motion_detected) return "Trezire PIR: Mișcare activă";
      return `Ultima mișcare: ${this.lastMotionElapsedLabel}`;
    },

    // Strict active window: ONLY non-null when effectiveHHMM is inside [startTime, endTime]
    get currentActiveWindow() {
      const list = this.todaySchedule;
      if (list.length === 0) return null;
      const nowHHMM = this.effectiveHHMM;
      const matching = list.filter((i) => i.startTime <= nowHHMM && nowHHMM <= i.endTime);
      if (matching.length === 0) return null;

      // Prefer unconfirmed pill window -> unconfirmed wake -> pill -> first match
      const unconfPill = matching.find((i) => i.type === "pill" && !this.isConfirmedToday(i.id));
      if (unconfPill) return unconfPill;
      const unconfAny = matching.find((i) => !this.isConfirmedToday(i.id));
      if (unconfAny) return unconfAny;
      const pill = matching.find((i) => i.type === "pill");
      return pill || matching[0];
    },

    // Next upcoming schedule item when outside any active window
    get nextScheduledItem() {
      const list = this.todaySchedule;
      const nowHHMM = this.effectiveHHMM;
      const laterToday = list.find((i) => i.startTime > nowHHMM);
      if (laterToday) {
        return { ...laterToday, tomorrow: false };
      }
      const nextDayIdx = (this.effectiveWeekdayIdx + 1) % 7;
      const tomorrowList = this.scheduleForDay(nextDayIdx);
      if (tomorrowList.length > 0) {
        return { ...tomorrowList[0], tomorrow: true, dayName: this.weekdays[nextDayIdx]?.name };
      }
      return null;
    },

    get upcomingPreviewText() {
      const next = this.nextScheduledItem;
      if (!next) return "Nicio programare configurată.";
      if (next.tomorrow) {
        return `Nicio programare activă acum — Următoarea ${next.dayName} la ${next.startTime} (${next.title})`;
      }
      return `Următoarea programare: ${next.startTime} • ${next.title}`;
    },

    get activeScheduleStatusLabel() {
      const active = this.currentActiveWindow;
      if (active) {
        return this.isConfirmedToday(active.id) ? "Confirmat" : "Activ Acum";
      }
      if (this.missedPillAlert) return "Pastilă Neconfirmată";
      return "În așteptare";
    },

    evaluateScheduleAlerts() {
      const list = this.todaySchedule;
      const nowHHMM = this.effectiveHHMM;
      const dayKey = this.effectiveDayKey;
      const dismissed = this.dismissedMissedByDay[dayKey] || [];

      // Check missed pill windows that have already ended strictly before effectiveHHMM
      const missedPill = list.find(
        (i) =>
          i.type === "pill" &&
          i.endTime < nowHHMM &&
          !this.isConfirmedToday(i.id) &&
          !dismissed.includes(i.id)
      );

      if (missedPill) {
        const label = `${missedPill.startTime} – ${missedPill.endTime}`;
        this.missedPillWindowId = missedPill.id;
        this.missedPillWindowLabel = label;
        this.missedPillAlert = true;
        const logKey = `${dayKey}:${missedPill.id}`;
        if (!this.loggedMissedKeys.includes(logKey)) {
          this.loggedMissedKeys.push(logKey);
          this.pushLocalAlert({
            event_type: "missed_medication",
            severity: "warning",
            message: `Notificare Familie: Pastila din intervalul ${label} nu a fost confirmată`,
            snapshot_filename: null,
          });
        }
      } else {
        this.missedPillAlert = false;
        this.missedPillWindowId = null;
      }

      // Prolonged inactivity (> 30m) OR missed wake window when in Admin Custom Clock mode
      if (this.isProlongedInactivity) {
        this.noMotionAlarmActive = true;
      } else if (this.clockMode === "custom") {
        const wake = this.todayWakeItem;
        if (wake && wake.endTime < nowHHMM && !this.isConfirmedToday(wake.id) && !this.sensors.motion_detected) {
          this.noMotionAlarmActive = true;
        }
      }
    },

    confirmCurrentSchedule() {
      const item = this.currentActiveWindow;
      if (!item) return;
      this.confirmScheduleItem(item);
    },

    confirmScheduleItem(item) {
      if (!item) return;
      const key = this.effectiveDayKey;
      const currentDay = { ...(this.confirmationsByDate[key] || {}) };
      currentDay[item.id] = new Date().toISOString();
      this.confirmationsByDate = { ...this.confirmationsByDate, [key]: currentDay };
      this.saveConfirmationsStorage();

      this.evaluateScheduleAlerts();
      this.pushLocalAlert({
        event_type: "pill_confirmed",
        severity: "info",
        message: `Confirmare ${item.type === "wake" ? "trezire" : "pastile"}: ${item.title} (${item.startTime}–${item.endTime})`,
        snapshot_filename: null,
      });
      this.showToast(`Confirmat: ${item.title}`);
    },

    // --- Admin Access Control (RFID Key/Card OR PIN 1234) ---
    unlockAdminWithPin() {
      if (this.adminPinInput.trim() === "1234") {
        this.adminUnlocked = true;
        this.adminPinInput = "";
        this.adminPinError = "";
        this.showToast("Admin deblocat prin PIN 1234");
      } else {
        this.adminPinError = "PIN incorect (folosiți 1234)";
      }
    },

    lockAdmin() {
      this.adminUnlocked = false;
      this.editingScheduleId = null;
      this.showToast("Mod Admin blocat");
    },

    simulateRfidKeyOrCardScan() {
      this.rfidState = "authorized";
      this.rfidStatusText = "Cheie / Card Autorizat";
      this.adminUnlocked = true;
      this.adminPinError = "";
      this.pushLocalAlert({
        event_type: "rfid_authorized",
        severity: "info",
        message: "RFID RC522: Cheie / Card Autorizat scanat — Admin deblocat",
        snapshot_filename: null,
      });
      this.showToast("Cheie / Card RFID Autorizat — Admin deblocat");
    },

    async simulateUnknownRfidCard() {
      this.rfidState = "unauthorized";
      this.rfidStatusText = "Card Necunoscut";
      let snapFilename = null;
      try {
        const res = await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        if (res && res.snapshot) snapFilename = res.snapshot;
        if (res && res.event && res.event.id !== undefined) {
          this.suppressedBackendEventIds = [...this.suppressedBackendEventIds, res.event.id];
        }
      } catch (_) {}

      this.pushLocalAlert({
        event_type: "rfid_unauthorized",
        severity: "critical",
        message: "RFID RC522: Card Necunoscut detectat la ușă!",
        snapshot_filename: snapFilename,
      });
      this.showToast("Alertă RFID: Card Necunoscut!");
    },

    // --- Schedule CRUD (Admin Only) ---
    toggleFormDay(dayIdx) {
      if (!this.adminUnlocked) return;
      if (this.scheduleForm.days.includes(dayIdx)) {
        if (this.scheduleForm.days.length > 1) {
          this.scheduleForm.days = this.scheduleForm.days.filter((d) => d !== dayIdx);
        }
      } else {
        this.scheduleForm.days = [...this.scheduleForm.days, dayIdx].sort((a, b) => a - b);
      }
    },

    startEditSchedule(item) {
      if (!this.adminUnlocked) return;
      this.editingScheduleId = item.id;
      this.scheduleForm = {
        startTime: item.startTime,
        endTime: item.endTime,
        title: item.title,
        type: item.type || "pill",
        days: [...(item.days || [0, 1, 2, 3, 4, 5, 6])],
      };
      this.scheduleFormError = "";
    },

    cancelEditSchedule() {
      this.editingScheduleId = null;
      this.scheduleForm = {
        startTime: "09:00",
        endTime: "09:30",
        title: "",
        type: "pill",
        days: [this.selectedWeekday],
      };
      this.scheduleFormError = "";
    },

    saveScheduleForm() {
      if (!this.adminUnlocked) return;
      const title = this.scheduleForm.title.trim();
      if (!title) {
        this.scheduleFormError = "Introduceți titlul intervalului.";
        return;
      }
      if (!this.scheduleForm.startTime || !this.scheduleForm.endTime) {
        this.scheduleFormError = "Selectați orele de început și sfârșit.";
        return;
      }
      const days = this.scheduleForm.days.length > 0 ? [...this.scheduleForm.days] : [this.selectedWeekday];

      if (this.editingScheduleId) {
        this.scheduleItems = this.scheduleItems.map((it) =>
          it.id === this.editingScheduleId
            ? {
                ...it,
                startTime: this.scheduleForm.startTime,
                endTime: this.scheduleForm.endTime,
                title,
                type: this.scheduleForm.type,
                days,
              }
            : it
        );
        this.showToast("Interval actualizat");
      } else {
        this.scheduleItems = [
          ...this.scheduleItems,
          {
            id: `sched_${Date.now()}`,
            startTime: this.scheduleForm.startTime,
            endTime: this.scheduleForm.endTime,
            title,
            type: this.scheduleForm.type,
            days,
          },
        ];
        this.showToast("Interval adăugat în program");
      }

      this.saveScheduleStorage();
      this.cancelEditSchedule();
      this.evaluateScheduleAlerts();
    },

    deleteScheduleItem(itemId) {
      if (!this.adminUnlocked) return;
      this.scheduleItems = this.scheduleItems.filter((it) => it.id !== itemId);
      if (this.editingScheduleId === itemId) {
        this.cancelEditSchedule();
      }
      this.saveScheduleStorage();
      this.evaluateScheduleAlerts();
      this.showToast("Interval șters");
    },

    // --- Demo Care Scenario Triggers ---
    simulateMissedMedication() {
      const morning = this.scheduleItems.find((i) => i.id === "sched_pill_morning") || this.todaySchedule[0];
      const dayKey = this.effectiveDayKey;
      if (morning) {
        const dayMap = { ...(this.confirmationsByDate[dayKey] || {}) };
        delete dayMap[morning.id];
        this.confirmationsByDate = { ...this.confirmationsByDate, [dayKey]: dayMap };
        this.saveConfirmationsStorage();

        const dismissed = (this.dismissedMissedByDay[dayKey] || []).filter((id) => id !== morning.id);
        this.dismissedMissedByDay = { ...this.dismissedMissedByDay, [dayKey]: dismissed };
        this.saveDismissedMissedStorage();

        this.missedPillWindowId = morning.id;
        this.missedPillWindowLabel = `${morning.startTime} – ${morning.endTime}`;
      } else {
        this.missedPillWindowLabel = "08:00 – 08:30";
      }

      this.missedPillAlert = true;
      this.pushLocalAlert({
        event_type: "missed_medication",
        severity: "warning",
        message: `Notificare Familie: Pastila din intervalul ${this.missedPillWindowLabel} nu a fost confirmată`,
        snapshot_filename: null,
      });
      this.showToast("Notificare Familie: Pastilă neluată!");
    },

    async simulateNoMotionAlarm() {
      this.sensors = { ...this.sensors, motion_detected: false };
      this.lastMotionAt = Date.now() - 45 * 60 * 1000;
      this.noMotionAlarmActive = true;

      let snapFilename = null;
      try {
        const res = await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        if (res && res.snapshot) snapFilename = res.snapshot;
        if (res && res.event && res.event.id !== undefined) {
          this.suppressedBackendEventIds = [...this.suppressedBackendEventIds, res.event.id];
        }
      } catch (_) {}

      this.pushLocalAlert({
        event_type: "no_motion_family_alarm",
        severity: "critical",
        message: "ALARMĂ FAMILIE: Nicio mișcare detectată! Verificați starea persoanei.",
        snapshot_filename: snapFilename,
      });
      this.showToast("ALARMĂ FAMILIE: Lipsă mișcare!");
    },

    // --- Smart Sleep Mode: 5-Second Single-Face Gaze Wake-Up with Gradual Decay ---
    get gazeProgressPercent() {
      return Math.min(100, Math.round((this.gazeElapsedMs / 5000) * 100));
    },

    get gazeSecondsText() {
      return `${(Math.min(5000, this.gazeElapsedMs) / 1000).toFixed(1)}s / 5.0s`;
    },

    get gazeStatusLabel() {
      if (this.gazeSimulated) {
        return `Simulare privire activă: ${this.gazeSecondsText}`;
      }
      if (this.gazeActive) {
        return `Privire detectată: ${this.gazeSecondsText}`;
      }
      if (this.gazeElapsedMs > 0) {
        if (this.gazeBlockedReason === "dark" || this.gazeBlockedReason === "uniform") {
          return `Cameră acoperită / întuneric — scădere: ${this.gazeSecondsText}`;
        }
        return `Privire întreruptă (scădere lentă): ${this.gazeSecondsText}`;
      }
      if (this.gazeBlockedReason === "dark" || this.gazeBlockedReason === "uniform") {
        return "Cameră acoperită / întuneric — detecție oprită";
      }
      if (this.gazeBlockedReason === "stale") {
        return "Stream cameră inactiv — detecție oprită";
      }
      if (this.gazeLastFaceCount > 1 || this.gazeBlockedReason === "multi") {
        return "Mai multe fețe detectate — necesară o singură persoană";
      }
      return "Se caută privirea...";
    },

    enterSleepMode() {
      this.sleepMode = true;
      this.logsDrawerOpen = false;
      this.gazeElapsedMs = 0;
      this.gazeActive = false;
      this.gazeSimulated = false;
      this.gazeLastFaceCount = 0;
      this.gazeBlockedReason = null;
      this.gazePrevChecksum = null;
      this.gazeStaleTicks = 0;
      this.gazePrevCenterFrame = null;
      this.gazeStaticCenterTicks = 0;
      this.videoStreamKey = Date.now();
      this.startSleepGazeLoop();
    },

    ensureSleepCanvas() {
      if (!this.gazeCanvas) {
        this.gazeCanvas = document.createElement("canvas");
        this.gazeCanvas.width = 160;
        this.gazeCanvas.height = 90;
        this.gazeCtx = this.gazeCanvas.getContext("2d", { willReadFrequently: true });
      }
      return this.gazeCtx;
    },

    isSkinPixel(r, g, b) {
      const cb = 128 - 0.168736 * r - 0.331264 * g + 0.5 * b;
      const cr = 128 + 0.5 * r - 0.418688 * g - 0.081312 * b;
      return (
        r > 65 &&
        g > 40 &&
        b > 20 &&
        r > g &&
        r > b &&
        Math.abs(r - g) > 12 &&
        cb >= 77 &&
        cb <= 127 &&
        cr >= 133 &&
        cr <= 175
      );
    },

    /**
     * Hard gate: reject dark, uniform/covered, or frozen frames before any detector runs.
     */
    computeFrameGateMetrics(frame) {
      const W = 160;
      const H = 90;
      let fullLumaSum = 0;
      let fullCount = 0;
      let checksum = 0;

      let centerLumaSum = 0;
      let centerLumaSqSum = 0;
      let centerCount = 0;
      let gradSum = 0;
      let gradCount = 0;
      let centerDiffSum = 0;
      const curCenterLuma = new Uint8Array(64 * 88);
      let cIdx = 0;

      // Center ROI: x in [36..124), y in [14..78) -> 88x64 (excludes top-left timestamp watermark)
      for (let y = 0; y < H; y++) {
        for (let x = 0; x < W; x++) {
          const i = (y * W + x) * 4;
          const r = frame[i];
          const g = frame[i + 1];
          const b = frame[i + 2];
          const luma = 0.299 * r + 0.587 * g + 0.114 * b;

          fullLumaSum += luma;
          fullCount++;
          if ((x & 3) === 0 && (y & 3) === 0) {
            checksum = (checksum * 31 + Math.round(luma)) & 0x7fffffff;
          }

          if (y >= 14 && y < 78 && x >= 36 && x < 124) {
            centerLumaSum += luma;
            centerLumaSqSum += luma * luma;
            centerCount++;
            const qLuma = Math.round(luma);
            curCenterLuma[cIdx] = qLuma;
            if (this.gazePrevCenterFrame) {
              centerDiffSum += Math.abs(qLuma - this.gazePrevCenterFrame[cIdx]);
            }
            cIdx++;

            if (x + 2 < 124 && y + 2 < 78) {
              const iRight = (y * W + (x + 2)) * 4;
              const iDown = ((y + 2) * W + x) * 4;
              const lRight = 0.299 * frame[iRight] + 0.587 * frame[iRight + 1] + 0.114 * frame[iRight + 2];
              const lDown = 0.299 * frame[iDown] + 0.587 * frame[iDown + 1] + 0.114 * frame[iDown + 2];
              gradSum += Math.abs(luma - lRight) + Math.abs(luma - lDown);
              gradCount++;
            }
          }
        }
      }

      const avgCenterDiff = this.gazePrevCenterFrame ? centerDiffSum / Math.max(1, centerCount) : 1.0;
      this.gazePrevCenterFrame = curCenterLuma;

      if (this.gazePrevChecksum !== null && checksum === this.gazePrevChecksum) {
        this.gazeStaleTicks++;
      } else {
        this.gazeStaleTicks = 0;
      }
      this.gazePrevChecksum = checksum;

      if (avgCenterDiff < 0.08) {
        this.gazeStaticCenterTicks++;
      } else {
        this.gazeStaticCenterTicks = 0;
      }

      const fullAvgLuma = fullLumaSum / Math.max(1, fullCount);
      const centerAvgLuma = centerLumaSum / Math.max(1, centerCount);
      const centerVar = Math.max(0, centerLumaSqSum / Math.max(1, centerCount) - centerAvgLuma * centerAvgLuma);
      const centerStdDev = Math.sqrt(centerVar);
      const avgGradient = gradSum / Math.max(1, gradCount);

      return {
        fullAvgLuma,
        centerAvgLuma,
        centerStdDev,
        avgGradient,
        isStale: this.gazeStaleTicks >= 15,
        isStaticCenter: this.gazeStaticCenterTicks >= 20,
      };
    },

    async evaluateGazeCanvas() {
      const ctx = this.ensureSleepCanvas();
      if (!ctx) return { singleFace: false, faceCount: 0, reason: "stale" };

      const frame = ctx.getImageData(0, 0, 160, 90).data;
      const metrics = this.computeFrameGateMetrics(frame);

      // 1. Hard Gate: Minimum brightness check (< 28 => dark/tape/lens cap)
      if (metrics.fullAvgLuma < 28 || metrics.centerAvgLuma < 28) {
        return { singleFace: false, faceCount: 0, reason: "dark" };
      }

      // 2. Hard Gate: Minimum spatial contrast / variance check (stdDev < 14 => finger/uniform surface)
      if (metrics.centerStdDev < 14 || metrics.avgGradient < 3.5) {
        return { singleFace: false, faceCount: 0, reason: "uniform" };
      }

      // 3. Stale / frozen frame guard
      if (metrics.isStale) {
        return { singleFace: false, faceCount: 0, reason: "stale" };
      }

      // 4. Primary Path: Browser FaceDetector API (exclusive when supported — no loose fallback)
      if (this.gazeFaceDetector) {
        try {
          const faces = await this.gazeFaceDetector.detect(this.gazeCanvas);
          const validFaces = (faces || []).filter((f) => {
            const box = f.boundingBox;
            return (
              box &&
              box.width >= 160 * 0.12 &&
              box.width <= 160 * 0.75 &&
              box.height >= 90 * 0.15
            );
          });
          if (validFaces.length === 1) {
            const box = validFaces[0].boundingBox;
            const cx = box.x + box.width / 2;
            const cy = box.y + box.height / 2;
            const centered = cx >= 32 && cx <= 128 && cy >= 14 && cy <= 76;
            return {
              singleFace: centered,
              faceCount: 1,
              reason: centered ? null : "offcenter",
            };
          }
          return {
            singleFace: false,
            faceCount: validFaces.length,
            reason: validFaces.length > 1 ? "multi" : null,
          };
        } catch (_) {
          return { singleFace: false, faceCount: 0, reason: null };
        }
      }

      // 5. Fallback Path (Chromium / Raspberry Pi OS without FaceDetector):
      // Require ALL checks: center oval skin ratio (18%-78%), non-skin outer frame,
      // single skin cluster, bilateral eye/brow dark-feature contrast bands, and live micro-variation.
      if (metrics.isStaticCenter) {
        return { singleFace: false, faceCount: 0, reason: "uniform" };
      }

      const W = 160;
      const H = 90;
      const cols = 16;
      const colCounts = new Array(cols).fill(0);

      let ovalSkin = 0;
      let ovalPixels = 0;
      let ovalSkinLumaSum = 0;
      let outerSkin = 0;
      let outerPixels = 0;
      let wholeSkin = 0;
      let wholePixels = 0;

      // Bilateral eye/brow regions inside upper-middle center oval
      let leftEyeSum = 0;
      let leftEyeCount = 0;
      let leftEyeDark = 0;
      let rightEyeSum = 0;
      let rightEyeCount = 0;
      let rightEyeDark = 0;
      let cheekSum = 0;
      let cheekCount = 0;

      for (let y = 14; y < H; y++) {
        for (let x = 0; x < W; x++) {
          const i = (y * W + x) * 4;
          const r = frame[i];
          const g = frame[i + 1];
          const b = frame[i + 2];
          const luma = 0.299 * r + 0.587 * g + 0.114 * b;
          const skin = this.isSkinPixel(r, g, b);

          wholePixels++;
          if (skin) wholeSkin++;

          const dx = (x - 80) / 42;
          const dy = (y - 46) / 32;
          if (dx * dx + dy * dy <= 1.0) {
            ovalPixels++;
            if (skin) {
              ovalSkin++;
              ovalSkinLumaSum += luma;
              const colIdx = Math.min(cols - 1, Math.max(0, Math.floor(((x - 38) / 84) * cols)));
              colCounts[colIdx]++;
            }
          } else if (x < 24 || x >= 136 || y >= 78) {
            outerPixels++;
            if (skin) outerSkin++;
          }
        }
      }

      const centerSkinRatio = ovalSkin / Math.max(1, ovalPixels);
      const outerSkinRatio = outerSkin / Math.max(1, outerPixels);
      const wholeSkinRatio = wholeSkin / Math.max(1, wholePixels);

      // Reject finger covering lens (whole frame skin-colored or outer border matches center)
      if (
        wholeSkinRatio > 0.75 ||
        centerSkinRatio < 0.18 ||
        centerSkinRatio > 0.78 ||
        centerSkinRatio - outerSkinRatio < 0.1
      ) {
        const coveredLike = wholeSkinRatio > 0.75 || (outerSkinRatio >= 0.15 && centerSkinRatio - outerSkinRatio < 0.1);
        return {
          singleFace: false,
          faceCount: 0,
          reason: coveredLike ? "uniform" : null,
        };
      }

      // Single centered horizontal skin cluster check
      let clusters = 0;
      let inCluster = false;
      for (let c = 0; c < cols; c++) {
        const active = colCounts[c] >= 10;
        if (active && !inCluster) {
          clusters++;
          inCluster = true;
        } else if (!active) {
          inCluster = false;
        }
      }
      if (clusters !== 1) {
        return {
          singleFace: false,
          faceCount: clusters,
          reason: clusters > 1 ? "multi" : null,
        };
      }

      // Eye / brow dark-feature contrast bands vs. cheek/forehead luminance
      const avgFaceSkinLuma = ovalSkinLumaSum / Math.max(1, ovalSkin);
      const darkEyeCutoff = avgFaceSkinLuma * 0.78;
      for (let y = 24; y < 62; y++) {
        for (let x = 52; x < 108; x++) {
          const i = (y * W + x) * 4;
          const luma = 0.299 * frame[i] + 0.587 * frame[i + 1] + 0.114 * frame[i + 2];
          if (y >= 24 && y < 44) {
            if (x >= 54 && x < 78) {
              leftEyeSum += luma;
              leftEyeCount++;
              if (luma < darkEyeCutoff) leftEyeDark++;
            } else if (x >= 82 && x < 106) {
              rightEyeSum += luma;
              rightEyeCount++;
              if (luma < darkEyeCutoff) rightEyeDark++;
            }
          } else if (y >= 46 && y < 60 && x >= 58 && x < 102) {
            cheekSum += luma;
            cheekCount++;
          }
        }
      }

      const leftDarkRatio = leftEyeDark / Math.max(1, leftEyeCount);
      const rightDarkRatio = rightEyeDark / Math.max(1, rightEyeCount);
      const leftEyeAvg = leftEyeSum / Math.max(1, leftEyeCount);
      const rightEyeAvg = rightEyeSum / Math.max(1, rightEyeCount);
      const cheekAvg = cheekSum / Math.max(1, cheekCount);

      const hasEyeBands =
        leftDarkRatio >= 0.04 &&
        rightDarkRatio >= 0.04 &&
        cheekAvg - leftEyeAvg >= 8 &&
        cheekAvg - rightEyeAvg >= 8;

      return {
        singleFace: hasEyeBands,
        faceCount: hasEyeBands ? 1 : 0,
        reason: null,
      };
    },

    async detectSingleFaceFromSleepFeed() {
      const img = this.$refs.sleepCamImg;
      if (!img || !img.complete || img.naturalWidth <= 0) {
        return { singleFace: false, faceCount: 0, reason: "stale" };
      }
      const ctx = this.ensureSleepCanvas();
      if (!ctx) return { singleFace: false, faceCount: 0, reason: "stale" };

      try {
        ctx.drawImage(img, 0, 0, 160, 90);
      } catch (_) {
        return { singleFace: false, faceCount: 0, reason: "stale" };
      }

      return this.evaluateGazeCanvas();
    },

    startSleepGazeLoop() {
      this.stopGazeTimers();
      this.gazeTickTimer = setInterval(async () => {
        if (!this.sleepMode) {
          this.stopGazeTimers();
          return;
        }

        if (this.gazeSimulated) {
          this.gazeActive = true;
          this.gazeLastFaceCount = 1;
          this.gazeBlockedReason = null;
          this.gazeElapsedMs = Math.min(5000, this.gazeElapsedMs + 100);
          if (this.gazeElapsedMs >= 5000) {
            this.wakeFromSleep("gaze");
          }
          return;
        }

        if (this.gazeDetectingFrame) return;
        this.gazeDetectingFrame = true;
        try {
          const res = await this.detectSingleFaceFromSleepFeed();
          this.gazeLastFaceCount = res.faceCount;
          this.gazeBlockedReason = res.reason || null;
          if (res.singleFace) {
            this.gazeActive = true;
            this.gazeElapsedMs = Math.min(5000, this.gazeElapsedMs + 100);
            if (this.gazeElapsedMs >= 5000) {
              this.wakeFromSleep("face");
            }
          } else {
            // Gradual decay (-1.2s per second = -120ms per 100ms tick) — never instant reset
            this.gazeActive = false;
            if (this.gazeElapsedMs > 0) {
              this.gazeElapsedMs = Math.max(0, this.gazeElapsedMs - 120);
            }
          }
        } finally {
          this.gazeDetectingFrame = false;
        }
      }, 100);
    },

    toggleSimulatedGaze() {
      if (!this.sleepMode) return;
      this.gazeSimulated = !this.gazeSimulated;
      if (!this.gazeSimulated) {
        this.gazeActive = false;
      }
    },

    stopGazeTimers() {
      if (this.gazeTickTimer) {
        clearInterval(this.gazeTickTimer);
        this.gazeTickTimer = null;
      }
      this.gazeDetectingFrame = false;
      this.gazeActive = false;
      this.gazeSimulated = false;
      this.gazeElapsedMs = 0;
      this.gazeLastFaceCount = 0;
      this.gazeBlockedReason = null;
      this.gazePrevChecksum = null;
      this.gazeStaleTicks = 0;
      this.gazePrevCenterFrame = null;
      this.gazeStaticCenterTicks = 0;
    },

    wakeFromSleep(reason = "touch") {
      this.stopGazeTimers();
      this.sleepMode = false;
      this.activeTab = "dashboard";
      if (reason === "gaze" || reason === "face") {
        this.showToast("Trezire automată prin privire (5s)");
      } else {
        this.showToast("Ecran activat");
      }
    },

    // --- UI Formatting & Device Helpers ---
    pushLocalAlert({ event_type, severity, message, snapshot_filename = null }) {
      this.localAlerts = [
        {
          id: `local-${Date.now()}-${Math.floor(Math.random() * 1000)}`,
          timestamp: new Date().toISOString(),
          event_type,
          severity,
          message,
          snapshot_filename,
          mode_at_event: this.mode,
          acknowledged: false,
        },
        ...this.localAlerts,
      ].slice(0, 30);
    },

    deviceCardClass(devId) {
      const active = Boolean(this.devices[devId]);
      if (devId === "door_lock") {
        return active
          ? "bg-emerald-500/15 border-emerald-400/60 text-white shadow-lg shadow-emerald-500/10"
          : "bg-amber-500/15 border-amber-400/70 text-amber-50 shadow-lg shadow-amber-500/10";
      }
      if (!active) {
        return "bg-slate-900/95 border-slate-700/80 text-slate-200 hover:bg-slate-800/90 hover:border-slate-600";
      }
      if (devId === "fan_relay") {
        return "bg-sky-500/15 border-sky-400/70 text-white shadow-lg shadow-sky-500/15";
      }
      return "bg-amber-500/15 border-amber-400/70 text-white shadow-lg shadow-amber-500/15";
    },

    devicePillClass(devId) {
      const active = Boolean(this.devices[devId]);
      if (devId === "door_lock") {
        return active ? "bg-emerald-400 text-slate-950" : "bg-amber-400 text-slate-950";
      }
      if (!active) {
        return "bg-slate-800 text-slate-300 border border-slate-700";
      }
      return devId === "fan_relay"
        ? "bg-sky-400 text-slate-950"
        : "bg-amber-400 text-slate-950";
    },

    deviceStateLabel(devId) {
      const active = Boolean(this.devices[devId]);
      if (devId === "door_lock") {
        return active ? "BLOCAT" : "DESCHIS";
      }
      return active ? "PORNIT" : "OPRIT";
    },

    modeDisplayLabel(m) {
      const map = {
        home: "Monitorizare",
        away: "Supraveghere",
        night: "Mod Noapte",
      };
      return map[m] || String(m || "").toUpperCase();
    },

    snapshotUrl(filename) {
      if (!filename) return "";
      return `/api/snapshots/${encodeURIComponent(filename)}`;
    },

    formatTime(isoString) {
      if (!isoString) return "--:--:--";
      const d = new Date(isoString);
      if (Number.isNaN(d.getTime())) return isoString;
      return d.toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    },

    showToast(msg) {
      this.toastMessage = msg;
      if (this.toastTimer) clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => {
        this.toastMessage = "";
      }, 3000);
    },

    // --- Network & WebSocket ---
    async apiFetch(path, options = {}) {
      const res = await fetch(path, {
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...(options.headers || {}),
        },
        ...options,
      });

      if (res.status === 401) {
        this.authenticated = false;
        this.disconnectWebSocket();
        throw new Error("Unauthorized");
      }
      if (!res.ok) {
        let detail = `Request failed (${res.status})`;
        try {
          const body = await res.json();
          if (body && body.detail) detail = String(body.detail);
        } catch (_) {}
        throw new Error(detail);
      }
      return res.json();
    },

    async checkAuthAndConnect() {
      try {
        const status = await fetch("/api/auth/status", {
          credentials: "same-origin",
        }).then((r) => r.json());

        this.remotePinEnabled = Boolean(status.remote_pin_enabled);
        this.isLocalClient = Boolean(status.is_local);
        this.authenticated = Boolean(status.authenticated);
      } catch (err) {
        this.showToast("Conexiune indisponibilă");
      } finally {
        this.authChecked = true;
      }

      if (this.authenticated) {
        await this.fetchInitialStatus();
        this.connectWebSocket();
      }
    },

    async fetchInitialStatus() {
      try {
        const snapshot = await this.apiFetch("/api/status");
        this.applySnapshot(snapshot);
      } catch (_) {}
    },

    applySnapshot(snap) {
      if (!snap) return;
      this.mode = snap.mode || "home";
      this.alarmActive = Boolean(snap.alarm_active);
      this.hardwareMode = snap.hardware_mode || "simulation";
      this.cameraBackend = snap.camera_backend || "synthetic";
      if (snap.sensors) {
        this.sensors = { ...this.sensors, ...snap.sensors };
        if (this.sensors.motion_detected) {
          this.lastMotionAt = Date.now();
          this.noMotionAlarmActive = false;
          if (this.todayWakeItem && !this.isConfirmedToday(this.todayWakeItem.id)) {
            const key = this.effectiveDayKey;
            const dayMap = { ...(this.confirmationsByDate[key] || {}) };
            dayMap[this.todayWakeItem.id] = new Date().toISOString();
            this.confirmationsByDate = { ...this.confirmationsByDate, [key]: dayMap };
            this.saveConfirmationsStorage();
          }
        }
      }
      if (snap.devices) this.devices = { ...this.devices, ...snap.devices };
      if (Array.isArray(snap.rules)) this.rules = snap.rules;
      if (Array.isArray(snap.recent_events)) {
        this.backendEvents = snap.recent_events;
        this.detectRfidFromBackendEvents(snap.recent_events);
      }
      this.evaluateScheduleAlerts();
    },

    detectRfidFromBackendEvents(evList) {
      if (!Array.isArray(evList) || evList.length === 0) return;
      const latestRfid = evList.find(
        (e) =>
          String(e.event_type || "").toLowerCase().includes("rfid") ||
          String(e.message || "").toLowerCase().includes("rfid")
      );
      if (!latestRfid || latestRfid.acknowledged) return;
      const msg = String(latestRfid.message || "").toLowerCase();
      if (msg.includes("unauthor") || msg.includes("neautoriz") || msg.includes("necunoscut")) {
        this.rfidState = "unauthorized";
        this.rfidStatusText = "Card Necunoscut";
      } else if (msg.includes("author") || msg.includes("autoriz") || msg.includes("cheie")) {
        this.rfidState = "authorized";
        this.rfidStatusText = "Cheie / Card Autorizat";
        this.adminUnlocked = true;
      }
    },

    connectWebSocket() {
      this.disconnectWebSocket();
      const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${wsProto}//${window.location.host}/ws`;

      const socket = new WebSocket(wsUrl);
      this.ws = socket;

      socket.onopen = () => {
        this.wsConnected = true;
      };

      socket.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "state_update" && msg.data) {
            this.applySnapshot(msg.data);
          } else if (msg.type === "security_event" && msg.data) {
            this.alarmActive = Boolean(msg.alarm_active);
            const exists = this.backendEvents.some((e) => e.id === msg.data.id);
            if (!exists) {
              this.backendEvents = [msg.data, ...this.backendEvents].slice(0, 50);
              this.detectRfidFromBackendEvents([msg.data]);
            }
            if (msg.data.severity === "critical") {
              this.showToast(msg.data.message);
            }
          }
        } catch (_) {}
      };

      socket.onclose = (ev) => {
        this.wsConnected = false;
        if (ev.code === 4401) {
          this.authenticated = false;
          return;
        }
        if (this.authenticated) {
          this.wsReconnectTimer = setTimeout(() => this.connectWebSocket(), 2000);
        }
      };

      socket.onerror = () => {
        this.wsConnected = false;
      };
    },

    disconnectWebSocket() {
      if (this.wsReconnectTimer) {
        clearTimeout(this.wsReconnectTimer);
        this.wsReconnectTimer = null;
      }
      if (this.ws) {
        try {
          this.ws.onclose = null;
          this.ws.close();
        } catch (_) {}
        this.ws = null;
      }
      this.wsConnected = false;
    },

    // --- Remote PIN Keypad Actions ---
    appendPinDigit(digit) {
      if (this.pinInput.length >= 4 || this.pinBusy) return;
      this.pinInput += String(digit);
      this.pinError = "";
      if (this.pinInput.length === 4) {
        this.submitPin();
      }
    },

    clearPin() {
      this.pinInput = "";
      this.pinError = "";
    },

    backspacePin() {
      this.pinInput = this.pinInput.slice(0, -1);
      this.pinError = "";
    },

    async submitPin() {
      if (this.pinInput.length !== 4 || this.pinBusy) return;
      this.pinBusy = true;
      this.pinError = "";
      try {
        const res = await fetch("/api/login", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin: this.pinInput }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          this.pinError = err.detail || "PIN incorect";
          this.pinInput = "";
          return;
        }
        this.authenticated = true;
        this.pinInput = "";
        this.videoStreamKey = Date.now();
        await this.fetchInitialStatus();
        this.connectWebSocket();
      } catch (_) {
        this.pinError = "Eroare conexiune";
      } finally {
        this.pinBusy = false;
      }
    },

    async logout() {
      await fetch("/api/logout", { method: "POST", credentials: "same-origin" });
      this.authenticated = false;
      this.disconnectWebSocket();
    },

    // --- Control & Care Actions ---
    async toggleDevice(deviceId) {
      const nextState = !this.devices[deviceId];
      this.devices[deviceId] = nextState;
      try {
        const res = await this.apiFetch(`/api/devices/${encodeURIComponent(deviceId)}`, {
          method: "POST",
          body: JSON.stringify({ state: nextState }),
        });
        if (res.devices) this.devices = res.devices;
      } catch (err) {
        this.devices[deviceId] = !nextState;
        this.showToast(err.message);
      }
    },

    async triggerSOS() {
      this.sosActive = true;
      let snapFilename = null;
      try {
        const res = await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        if (res && res.snapshot) snapFilename = res.snapshot;
        if (res && res.event && res.event.id !== undefined) {
          this.suppressedBackendEventIds = [...this.suppressedBackendEventIds, res.event.id];
        }
      } catch (_) {}

      this.pushLocalAlert({
        event_type: "sos_emergency",
        severity: "critical",
        message: "SOS ALERTĂ FAMILIE — Buton urgență apăsat!",
        snapshot_filename: snapFilename,
      });
      this.showToast("SOS trimis local către familie!");
    },

    async resetAlarm() {
      try {
        await this.apiFetch("/api/alarm/reset", { method: "POST" });
      } catch (err) {
        this.showToast(err.message);
      } finally {
        // If dismissing a missed pill notification, mark that missed pill window dismissed for today
        if (!this.criticalBannerActive && this.missedPillAlert && this.missedPillWindowId) {
          const dayKey = this.effectiveDayKey;
          const prev = this.dismissedMissedByDay[dayKey] || [];
          if (!prev.includes(this.missedPillWindowId)) {
            this.dismissedMissedByDay = {
              ...this.dismissedMissedByDay,
              [dayKey]: [...prev, this.missedPillWindowId],
            };
            this.saveDismissedMissedStorage();
          }
        }
        this.alarmActive = false;
        this.sosActive = false;
        this.noMotionAlarmActive = false;
        this.missedPillAlert = false;
        if (this.rfidState === "unauthorized") {
          this.rfidState = "waiting";
          this.rfidStatusText = "Așteptare Scanare";
        }
        this.showToast("Alertă confirmată / oprită");
      }
    },

    async toggleRule(rule) {
      if (!this.adminUnlocked) {
        this.showToast("Deblocați Admin pentru a modifica regulile");
        return;
      }
      const nextEnabled = !rule.enabled;
      try {
        const updated = await this.apiFetch(`/api/rules/${encodeURIComponent(rule.id)}`, {
          method: "PUT",
          body: JSON.stringify({
            enabled: nextEnabled,
            threshold: rule.threshold,
          }),
        });
        this.rules = this.rules.map((r) => (r.id === updated.id ? updated : r));
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async updateRuleThreshold(rule, delta) {
      if (!this.adminUnlocked) {
        this.showToast("Deblocați Admin pentru a modifica pragurile");
        return;
      }
      if (rule.threshold === null || rule.threshold === undefined) return;
      const nextVal = Math.max(0, Number((rule.threshold + delta).toFixed(1)));
      try {
        const updated = await this.apiFetch(`/api/rules/${encodeURIComponent(rule.id)}`, {
          method: "PUT",
          body: JSON.stringify({
            enabled: rule.enabled,
            threshold: nextVal,
          }),
        });
        this.rules = this.rules.map((r) => (r.id === updated.id ? updated : r));
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async captureSnapshot() {
      if (this.snapBusy) return;
      this.snapBusy = true;
      try {
        const res = await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        if (res && res.event) {
          const exists = this.backendEvents.some((e) => e.id === res.event.id);
          if (!exists) {
            this.backendEvents = [res.event, ...this.backendEvents].slice(0, 50);
          }
        }
        this.showToast("Captură foto salvată local");
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.snapBusy = false;
      }
    },

    async ackAllEvents() {
      try {
        await this.apiFetch("/api/events/ack", { method: "POST" });
        this.backendEvents = this.backendEvents.map((e) => ({ ...e, acknowledged: true }));
        this.localAlerts = this.localAlerts.map((e) => ({ ...e, acknowledged: true }));
        this.showToast("Evenimente confirmate");
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async triggerSim(eventType) {
      if (this.simBusy) return;
      this.simBusy = true;
      try {
        const res = await this.apiFetch("/api/simulate", {
          method: "POST",
          body: JSON.stringify({ event: eventType }),
        });
        if (res && res.sensors) {
          this.sensors = { ...this.sensors, ...res.sensors };
          if (this.sensors.motion_detected) {
            this.lastMotionAt = Date.now();
            this.noMotionAlarmActive = false;
          }
        }
        if (eventType === "reset") {
          this.sosActive = false;
          this.noMotionAlarmActive = false;
          this.missedPillAlert = false;
          this.rfidState = "waiting";
          this.rfidStatusText = "Așteptare Scanare";
          this.lastMotionAt = Date.now();
          this.showToast("Senzori & alerte resetate");
        } else {
          this.showToast(`Simulare activată: ${eventType.replace("_", " ")}`);
        }
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.simBusy = false;
      }
    },
  };
}
