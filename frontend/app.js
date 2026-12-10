/**
 * Network-agnostic Alpine.js controller for Smart Home & Care Kiosk (Raspberry Pi 7" 800x480 & Mobile).
 * Uses strictly relative /api/... paths and derives ws:/wss: dynamically from window.location.
 */
const SCHEDULE_STORAGE_KEY = "smarthome_weekly_schedule_v2";
const COMPLETED_TASKS_STORAGE_KEY = "smarthome_completed_tasks_v2";
const DISMISSED_TASKS_STORAGE_KEY = "smarthome_dismissed_tasks_v2";
const CLOCK_STORAGE_KEY = "smarthome_clock_v2";
const VENT_THRESHOLDS_STORAGE_KEY = "smarthome_vent_thresholds_v2";
const DELETED_SNAPSHOTS_STORAGE_KEY = "smarthome_deleted_snapshots_v2";

const DEFAULT_SCHEDULE = [
  {
    id: "sched_wake_0730",
    time: "07:30",
    title: "Verificare Trezire (PIR)",
    description: "Monitorizare activitate matinală în locuință",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_meds_0830",
    time: "08:30",
    title: "Pastile Dimineață",
    description: "Administrare tratament dimineață cu apă",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_meds_1330",
    time: "13:30",
    title: "Pastile Prânz",
    description: "Administrare tratament prânz după masă",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
  {
    id: "sched_meds_2000",
    time: "20:00",
    title: "Pastile Seară",
    description: "Administrare tratament seară și verificare ușă",
    days: [0, 1, 2, 3, 4, 5, 6],
  },
];

function toMinutes(hhmm) {
  if (!hhmm || !/^\d{2}:\d{2}$/.test(hhmm)) return -1;
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

function smartHomeApp() {
  return {
    // Active tab: "dashboard" | "program" | "camera" | "casa"
    activeTab: "dashboard",
    sleepMode: false,
    sleepEnteredAt: 0,
    sleepAutoWakeReason: "",

    // Clock & time source (System vs Admin Custom)
    clockText: "--:--",
    nowMs: Date.now(),
    clockMode: "system", // "system" | "custom"
    customClockDay: 0,
    customClockTime: "08:30",

    // Admin access exclusively via physical RFID keycard event
    adminUnlocked: false,
    lastProcessedRfidEventId: null,
    rfidState: "waiting", // "waiting" | "authorized" | "unauthorized"
    rfidStatusText: "Așteptare cartelă RFID",

    // Modals & drawers
    lightsModalOpen: false,
    fanModalOpen: false,
    logsDrawerOpen: false,
    settingsDrawerOpen: false,
    lightboxSnapshot: null,
    lightboxFilename: null,
    confirmDeleteFilename: null,
    deleteBusy: false,
    snapBusy: false,

    // Toast feedback
    toastMessage: "",
    toastTimer: null,

    // Auth & connection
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
    sensorTimer: null,
    clockTimer: null,

    // Backend-synced state (SystemSnapshot)
    mode: "home",
    alarmActive: false,
    sosActive: false,
    hardwareMode: "simulation",
    cameraBackend: "synthetic",
    sensorConnection: { source: "unavailable", telemetry_age_seconds: null, sensor_age_seconds: {} },
    sensorReceivedAt: null,
    sensorNow: performance.now(),
    sensors: {
      temperature: null,
      humidity: null,
      gas_level: null,
      motion_detected: null,
      door_open: null,
    },
    devices: {
      living_light: false,
      hallway_light: false,
      fan_relay: false,
      door_lock: true,
    },
    rules: [],
    backendEvents: [],
    localAlerts: [],
    suppressedBackendEventIds: [],
    deletedSnapshots: [],

    // Gas auto-ventilation hysteresis thresholds (kitchen fan_relay)
    gasAutoStartThreshold: 400,
    gasAutoStopThreshold: 200,
    gasAutoVentActive: false,
    lastAutoVentRequestAt: 0,
    automationSettings: {},
    settingsForm: {},
    settingsDirty: false,
    settingsBusy: false,
    demoMode: false,
    demoBusy: false,
    effectiveSettings: {},
    doorTimeoutApplied: null,
    settingFields: [
      { key: "gas_fan_off_seconds", label: "Ventilator: oprire după scăderea gazului", max: 3600, editableInDemo: true },
      { key: "hallway_home_seconds", label: "Hol: inactivitate Acasă", max: 3600 },
      { key: "hallway_night_seconds", label: "Hol: inactivitate Noapte", max: 3600 },
      { key: "hallway_away_seconds", label: "Hol: inactivitate Plecat", max: 3600 },
      { key: "hallway_manual_off_seconds", label: "Pauză după stingere manuală", min: 0, max: 3600 },
      { key: "door_unlock_seconds", label: "Timp de deblocare a încuietorii", max: 120 },
    ],

    // UI-only room lights & bathroom fan
    uiLights: {
      kitchen_light: false,
      bedroom_light: false,
      front_light: false,
      garden_light: false,
    },
    bathFanOn: false,

    // House light definitions (Hol & Living room map to real backend relays)
    houseLights: [
      { id: "hallway_light", label: "Hol", backend: true },
      { id: "kitchen_light", label: "Bucătărie", backend: false },
      { id: "bedroom_light", label: "Dormitor", backend: false },
      { id: "living_light", label: "Living room", backend: true },
      { id: "front_light", label: "Fața casei", backend: false },
      { id: "garden_light", label: "Grădină", backend: false },
    ],

    // Secondary 2x3 camera tiles (5 offline room images + entrance preview)
    secondaryCameraTiles: [
      { id: "dormitor", label: "Dormitor", image: "./assets/cameras/dormitor.jpg", isLiveDoor: false },
      { id: "bucatarie", label: "Bucătărie", image: "./assets/cameras/bucatarie.jpg", isLiveDoor: false },
      { id: "hol", label: "Hol", image: "./assets/cameras/hol.jpg", isLiveDoor: false },
      { id: "living", label: "Living room", image: "./assets/cameras/living.jpg", isLiveDoor: false },
      { id: "spate", label: "Spatele casei", image: "./assets/cameras/spate.jpg", isLiveDoor: false },
      { id: "intrare_prev", label: "Ușa de la intrare (Previzualizare)", image: "", isLiveDoor: true },
    ],

    // Tab 4: Interactive 2D house floorplan rooms
    selectedHouseRoom: "dormitor",
    houseRooms: [
      { id: "dormitor", label: "Dormitor", isReal: true, temp: 22.5, humidity: 46.0, gas: 110 },
      { id: "bucatarie", label: "Bucătărie", isReal: false, temp: 23.4, humidity: 51.0, gas: 135 },
      { id: "hol", label: "Hol", isReal: false, temp: 21.2, humidity: 44.0, gas: 95 },
      { id: "living", label: "Living room", isReal: false, temp: 22.8, humidity: 45.0, gas: 105 },
      { id: "baie", label: "Baie", isReal: false, temp: 24.1, humidity: 62.0, gas: 118 },
      { id: "intrare", label: "Intrare / Fața casei", isReal: false, temp: 16.5, humidity: 58.0, gas: 82 },
      { id: "gradina", label: "Grădină", isReal: false, temp: 14.8, humidity: 64.0, gas: 68 },
    ],

    // Weekly repeating schedule state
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
    completedByDay: {},
    dismissedByDay: {},
    scheduleForm: {
      time: "09:00",
      title: "",
      description: "",
      days: [0, 1, 2, 3, 4, 5, 6],
    },
    scheduleFormError: "",

    async init() {
      this.customClockDay = this.realWeekdayIdx();
      this.loadLocalStorageState();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
      this.clockTimer = setInterval(() => this.updateClock(), 1000);
      this.sensorTimer = setInterval(() => { this.sensorNow = performance.now(); }, 100);
      await this.checkAuthAndConnect();
    },

    destroy() {
      clearInterval(this.sensorTimer);
      clearInterval(this.clockTimer);
      this.disconnectWebSocket();
    },

    sensorAge(age) {
      if (age === null || age === undefined || this.sensorReceivedAt === null) return Infinity;
      return age + Math.max(0, this.sensorNow - this.sensorReceivedAt) / 1000;
    },

    get arduinoDisconnected() {
      return this.sensorConnection.source !== "gpio" &&
        this.sensorAge(this.sensorConnection.telemetry_age_seconds) >= 2;
    },

    sensorValue(name) {
      const age = this.sensorConnection.sensor_age_seconds[name];
      return this.sensorAge(age) >= 5 ? null : this.sensors[name];
    },

    sensorNumber(name, decimals = 1) {
      const value = this.sensorValue(name);
      return typeof value === "number" && Number.isFinite(value) ? value.toFixed(decimals) : "--";
    },

    realWeekdayIdx() {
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
            this.scheduleItems = parsed.map((it) => ({
              id: it.id || `sched_${Math.random().toString(36).slice(2, 8)}`,
              time: it.time || it.startTime || "08:30",
              title: String(it.title || "Eveniment"),
              description: String(it.description || ""),
              days: Array.isArray(it.days) && it.days.length > 0 ? it.days : [0, 1, 2, 3, 4, 5, 6],
            }));
          }
        }
      } catch (_) {}

      if (!Array.isArray(this.scheduleItems) || this.scheduleItems.length === 0) {
        this.scheduleItems = DEFAULT_SCHEDULE.map((item) => ({ ...item, days: [...item.days] }));
        this.saveScheduleStorage();
      }

      try {
        const rawComp = localStorage.getItem(COMPLETED_TASKS_STORAGE_KEY);
        if (rawComp) {
          const parsed = JSON.parse(rawComp);
          if (parsed && typeof parsed === "object") this.completedByDay = parsed;
        }
      } catch (_) {
        this.completedByDay = {};
      }

      try {
        const rawDism = localStorage.getItem(DISMISSED_TASKS_STORAGE_KEY);
        if (rawDism) {
          const parsed = JSON.parse(rawDism);
          if (parsed && typeof parsed === "object") this.dismissedByDay = parsed;
        }
      } catch (_) {
        this.dismissedByDay = {};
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
        const rawVent = localStorage.getItem(VENT_THRESHOLDS_STORAGE_KEY);
        if (rawVent) {
          const v = JSON.parse(rawVent);
          if (v && typeof v.start === "number" && typeof v.stop === "number") {
            this.gasAutoStartThreshold = v.start;
            this.gasAutoStopThreshold = v.stop;
          }
        }
      } catch (_) {}

      try {
        const rawDel = localStorage.getItem(DELETED_SNAPSHOTS_STORAGE_KEY);
        if (rawDel) {
          const arr = JSON.parse(rawDel);
          if (Array.isArray(arr)) this.deletedSnapshots = arr;
        }
      } catch (_) {}
    },

    saveScheduleStorage() {
      try {
        localStorage.setItem(SCHEDULE_STORAGE_KEY, JSON.stringify(this.scheduleItems));
      } catch (_) {}
    },

    saveCompletedStorage() {
      try {
        localStorage.setItem(COMPLETED_TASKS_STORAGE_KEY, JSON.stringify(this.completedByDay));
      } catch (_) {}
    },

    saveDismissedStorage() {
      try {
        localStorage.setItem(DISMISSED_TASKS_STORAGE_KEY, JSON.stringify(this.dismissedByDay));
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

    saveVentThresholdsStorage() {
      try {
        localStorage.setItem(
          VENT_THRESHOLDS_STORAGE_KEY,
          JSON.stringify({
            start: Number(this.gasAutoStartThreshold),
            stop: Number(this.gasAutoStopThreshold),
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

    // --- Clock Helpers ---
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
        return `custom-${this.effectiveWeekdayIdx}`;
      }
      return this.realTodayKey();
    },

    get effectiveDayShort() {
      return this.weekdays[this.effectiveWeekdayIdx]?.short || "";
    },

    get effectiveDayName() {
      return this.weekdays[this.effectiveWeekdayIdx]?.name || "";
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
    },

    setClockMode(mode) {
      if (!this.adminUnlocked) {
        this.showToast("Scanează cartela RFID pentru acces Admin");
        return;
      }
      this.clockMode = mode === "custom" ? "custom" : "system";
      this.saveClockStorage();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
      this.showToast(
        this.clockMode === "custom"
          ? `Ceas Admin activ: ${this.effectiveDayName} ${this.effectiveHHMM}`
          : "Timpul Sistemului activ"
      );
    },

    applyCustomClockChange() {
      if (!this.adminUnlocked) return;
      this.clockMode = "custom";
      this.saveClockStorage();
      this.selectedWeekday = this.effectiveWeekdayIdx;
      this.updateClock();
    },

    // --- Navigation & Stream Isolation ---
    switchTab(tab) {
      this.activeTab = tab;
      if (tab === "camera") {
        this.videoStreamKey = Date.now();
      }
    },

    enterSleepMode() {
      this.sleepMode = true;
      this.sleepEnteredAt = Date.now();
      this.lightsModalOpen = false;
      this.fanModalOpen = false;
      this.logsDrawerOpen = false;
      this.settingsDrawerOpen = false;
    },

    wakeFromSleep(reason = "") {
      this.sleepMode = false;
      this.activeTab = "dashboard";
      if (reason) {
        this.sleepAutoWakeReason = reason;
        this.showToast(reason);
      } else {
        this.showToast("Ecran activat");
      }
    },

    get isCameraStreamActive() {
      return this.authenticated && this.activeTab === "camera" && !this.sleepMode;
    },

    get videoFeedUrl() {
      if (!this.isCameraStreamActive) return "";
      return `/video_feed?v=${this.videoStreamKey}`;
    },

    // --- Derived Sensor Metrics (Temperatură, Umiditate, Puritatea Aerului) ---
    get thermostatTarget() {
      const rule = this.rules.find((r) => r.id === "auto_fan_high_temp");
      if (rule && rule.threshold !== null && rule.threshold !== undefined) {
        return Number(rule.threshold);
      }
      return 28.0;
    },

    get airQualityThreshold() {
      const rule = this.rules.find((r) => r.id === "gas_leak_alert");
      if (rule && rule.threshold !== null && rule.threshold !== undefined) {
        return Number(rule.threshold);
      }
      return 300.0;
    },

    get isTempHigh() {
      return Number(this.sensors.temperature) >= this.thermostatTarget;
    },

    get isTempCold() {
      const t = Number(this.sensors.temperature);
      return t > 0 && t < 18.0;
    },

    get isHumidityAlert() {
      const h = Number(this.sensors.humidity);
      return h > 0 && (h < 30 || h > 70);
    },

    get isGasCritical() {
      return Number(this.sensors.gas_level) > Number(this.gasAutoStartThreshold || 400);
    },

    get isAirQualityWarning() {
      return Number(this.sensors.gas_level) > this.airQualityThreshold;
    },

    get airPurityPercent() {
      const gas = Math.max(0, Number(this.sensors.gas_level));
      // Scale 0..600 ppm -> 100%..0% air purity
      return Math.max(0, Math.min(100, Math.round(100 - (gas / 600) * 100)));
    },

    get airPurityBadgeText() {
      const gas = Number(this.sensors.gas_level);
      if (gas > Number(this.gasAutoStartThreshold || 400)) return "PERICOL GAZ";
      if (gas > this.airQualityThreshold) return "POLUAT";
      if (gas > Number(this.gasAutoStopThreshold || 200)) return "MODERAT";
      return "CURAT";
    },

    get tempBadgeText() {
      if (this.isTempHigh) return "RIDICATĂ";
      if (this.isTempCold) return "SCĂZUTĂ";
      return "OPTIM";
    },

    get humidityBadgeText() {
      const h = Number(this.sensors.humidity);
      if (h > 70) return "UMED";
      if (h > 0 && h < 30) return "USCAT";
      return "OPTIM";
    },

    // --- House Lights (6 rooms) & Ventilators (2 rooms) ---
    isLightOn(lightId) {
      if (lightId === "hallway_light") return Boolean(this.devices.hallway_light);
      if (lightId === "living_light") return Boolean(this.devices.living_light);
      return Boolean(this.uiLights[lightId]);
    },

    get activeLightsCount() {
      return this.houseLights.filter((l) => this.isLightOn(l.id)).length;
    },

    async setHouseLight(lightId, targetState) {
      const state = Boolean(targetState);
      if (lightId === "hallway_light" || lightId === "living_light") {
        await this.setDeviceState(lightId, state);
      } else {
        this.uiLights = { ...this.uiLights, [lightId]: state };
        const meta = this.houseLights.find((l) => l.id === lightId);
        this.showToast(`${meta ? meta.label : lightId}: ${state ? "Pornită" : "Oprită"}`);
      }
    },

    async setKitchenFan(state) {
      await this.setDeviceState("fan_relay", Boolean(state));
    },

    setBathFan(state) {
      this.bathFanOn = Boolean(state);
      this.showToast(`Ventilator Baie: ${this.bathFanOn ? "Pornit" : "Oprit"}`);
    },

    get activeFansCount() {
      return (this.devices.fan_relay ? 1 : 0) + (this.bathFanOn ? 1 : 0);
    },

    // --- Gas Hysteresis Auto-Ventilation (Start > 400 until < 200) ---
    async evaluateGasAutoVentilation() {
      const gas = Number(this.sensors.gas_level);
      const startThr = Number(this.gasAutoStartThreshold || 400);
      const stopThr = Math.min(startThr, Number(this.gasAutoStopThreshold || 200));
      const now = Date.now();

      if (gas > startThr) {
        if (!this.gasAutoVentActive) {
          this.gasAutoVentActive = true;
          this.pushLocalAlert({
            event_type: "gas_auto_vent_on",
            severity: "critical",
            message: `Gaz > ${startThr} ppm (${Math.round(gas)} ppm) — Ventilator Bucătărie pornit automat.`,
            snapshot_filename: null,
          });
        }
        if (!this.devices.fan_relay && now - this.lastAutoVentRequestAt > 1500) {
          this.lastAutoVentRequestAt = now;
          await this.setDeviceState("fan_relay", true, true);
        }
      } else if (this.gasAutoVentActive && gas < stopThr) {
        this.gasAutoVentActive = false;
        this.pushLocalAlert({
          event_type: "gas_auto_vent_off",
          severity: "info",
          message: `Gaz < ${stopThr} ppm (${Math.round(gas)} ppm) — Ventilator Bucătărie oprit automat.`,
          snapshot_filename: null,
        });
        if (this.devices.fan_relay && now - this.lastAutoVentRequestAt > 1500) {
          this.lastAutoVentRequestAt = now;
          await this.setDeviceState("fan_relay", false, true);
        }
      }
    },

    // --- Weekly Repeating Schedule & Dashboard Task Cards ---
    scheduleForDay(dayIdx) {
      return this.scheduleItems
        .filter((item) => Array.isArray(item.days) && item.days.includes(dayIdx))
        .slice()
        .sort((a, b) => String(a.time).localeCompare(String(b.time)));
    },

    get todaySchedule() {
      return this.scheduleForDay(this.effectiveWeekdayIdx);
    },

    isTaskCompletedToday(itemId) {
      const map = this.completedByDay[this.effectiveDayKey] || {};
      return Boolean(map[itemId]);
    },

    isTaskDismissedToday(itemId) {
      const arr = this.dismissedByDay[this.effectiveDayKey] || [];
      return arr.includes(itemId);
    },

    get completedTodayCount() {
      return this.todaySchedule.filter((i) => this.isTaskCompletedToday(i.id)).length;
    },

    // Active task prompt when active clock reaches scheduled time ([time, time + 30min])
    get currentActiveTask() {
      const nowMin = toMinutes(this.effectiveHHMM);
      if (nowMin < 0) return null;
      const list = this.todaySchedule;
      return (
        list.find((item) => {
          const itemMin = toMinutes(item.time);
          if (itemMin < 0) return false;
          const inWindow = nowMin >= itemMin && nowMin < itemMin + 30;
          return inWindow && !this.isTaskCompletedToday(item.id) && !this.isTaskDismissedToday(item.id);
        }) || null
      );
    },

    // Next task preview (especially highlighted within 30 minutes before scheduled time)
    get nextUpcomingTask() {
      const nowMin = toMinutes(this.effectiveHHMM);
      const list = this.todaySchedule;
      const laterToday = list.find((item) => {
        const itemMin = toMinutes(item.time);
        return itemMin > nowMin && !this.isTaskCompletedToday(item.id);
      });
      if (laterToday) {
        const diffMin = toMinutes(laterToday.time) - nowMin;
        return {
          ...laterToday,
          tomorrow: false,
          minutesUntil: diffMin,
          within30Min: diffMin > 0 && diffMin <= 30,
        };
      }
      const nextDayIdx = (this.effectiveWeekdayIdx + 1) % 7;
      const tomorrowList = this.scheduleForDay(nextDayIdx);
      if (tomorrowList.length > 0) {
        return {
          ...tomorrowList[0],
          tomorrow: true,
          dayName: this.weekdays[nextDayIdx]?.name || "",
          minutesUntil: null,
          within30Min: false,
        };
      }
      return null;
    },

    completeTask(item) {
      if (!item) return;
      const key = this.effectiveDayKey;
      const current = { ...(this.completedByDay[key] || {}) };
      current[item.id] = new Date().toISOString();
      this.completedByDay = { ...this.completedByDay, [key]: current };
      this.saveCompletedStorage();

      this.pushLocalAlert({
        event_type: "task_completed",
        severity: "info",
        message: `Task completat (${item.time}): ${item.title}`,
        snapshot_filename: null,
      });
      this.showToast(`Completat: ${item.title}`);
    },

    dismissActiveTask(item) {
      if (!item) return;
      const key = this.effectiveDayKey;
      const prev = this.dismissedByDay[key] || [];
      if (!prev.includes(item.id)) {
        this.dismissedByDay = { ...this.dismissedByDay, [key]: [...prev, item.id] };
        this.saveDismissedStorage();
      }
      this.showToast(`Prompt ascuns: ${item.title}`);
    },

    // --- Tab 2: Program Form CRUD ---
    toggleFormDay(dayIdx) {
      if (this.scheduleForm.days.includes(dayIdx)) {
        if (this.scheduleForm.days.length > 1) {
          this.scheduleForm.days = this.scheduleForm.days.filter((d) => d !== dayIdx);
        }
      } else {
        this.scheduleForm.days = [...this.scheduleForm.days, dayIdx].sort((a, b) => a - b);
      }
    },

    toggleAllFormDays() {
      if (this.scheduleForm.days.length === 7) {
        this.scheduleForm.days = [this.selectedWeekday];
      } else {
        this.scheduleForm.days = [0, 1, 2, 3, 4, 5, 6];
      }
    },

    addScheduleItem() {
      const title = this.scheduleForm.title.trim();
      const description = this.scheduleForm.description.trim();
      if (!title) {
        this.scheduleFormError = "Introduceți titlul evenimentului.";
        return;
      }
      if (!/^\d{2}:\d{2}$/.test(this.scheduleForm.time)) {
        this.scheduleFormError = "Selectați ora (HH:MM).";
        return;
      }
      const days =
        this.scheduleForm.days.length > 0 ? [...this.scheduleForm.days] : [this.selectedWeekday];

      const newItem = {
        id: `sched_${Date.now()}_${Math.floor(Math.random() * 1000)}`,
        time: this.scheduleForm.time,
        title,
        description: description || "Rutină zilnică programată",
        days,
      };

      this.scheduleItems = [...this.scheduleItems, newItem];
      this.saveScheduleStorage();

      this.scheduleForm = {
        time: "09:00",
        title: "",
        description: "",
        days: [0, 1, 2, 3, 4, 5, 6],
      };
      this.scheduleFormError = "";
      this.showToast(`Adăugat: ${newItem.time} • ${newItem.title}`);
    },

    deleteScheduleItem(itemId) {
      this.scheduleItems = this.scheduleItems.filter((it) => it.id !== itemId);
      this.saveScheduleStorage();
      this.showToast("Eveniment șters din program");
    },

    formatDaysShort(daysArr) {
      if (!Array.isArray(daysArr) || daysArr.length === 7) return "Zilnic (L–D)";
      return daysArr
        .slice()
        .sort((a, b) => a - b)
        .map((idx) => this.weekdays[idx]?.short || "")
        .join(", ");
    },

    // --- Tab 4: Interactive House Floorplan Helpers ---
    get selectedRoomData() {
      const room =
        this.houseRooms.find((r) => r.id === this.selectedHouseRoom) || this.houseRooms[0];
      if (room.isReal) {
        return {
          ...room,
          temp: Number(this.sensors.temperature).toFixed(1),
          humidity: Number(this.sensors.humidity).toFixed(1),
          gas: Math.round(Number(this.sensors.gas_level)),
          airPurityPct: this.airPurityPercent,
          airBadge: this.airPurityBadgeText,
          motion: Boolean(this.sensors.motion_detected),
        };
      }
      const airPct = Math.max(0, Math.min(100, Math.round(100 - (room.gas / 600) * 100)));
      return {
        ...room,
        temp: Number(room.temp).toFixed(1),
        humidity: Number(room.humidity).toFixed(1),
        gas: Math.round(room.gas),
        airPurityPct: airPct,
        airBadge: room.gas > 300 ? "MODERAT" : "CURAT",
        motion: false,
      };
    },

    // --- Active Banners (Gas > 400, PIR Alert, Door Breach, Auto-Wake, SOS) ---
    get criticalBannerActive() {
      return (
        this.sosActive ||
        this.isGasCritical ||
        this.rfidState === "unauthorized" ||
        this.alarmActive ||
        Boolean(this.sleepAutoWakeReason)
      );
    },

    get warningBannerActive() {
      if (this.criticalBannerActive) return false;
      return this.isAirQualityWarning || this.isTempHigh || this.isTempCold || this.isHumidityAlert;
    },

    get bannerActive() {
      return this.criticalBannerActive || this.warningBannerActive;
    },

    get bannerMessage() {
      if (this.sosActive) {
        return "SOS URGENȚĂ FAMILIE — Intervenție imediată solicitată!";
      }
      if (this.isGasCritical) {
        return `ALARMĂ CRITICĂ GAZ (${Math.round(this.sensors.gas_level)} ppm > ${this.gasAutoStartThreshold} ppm) — Ventilator Bucătărie PORNIT!`;
      }
      if (this.sleepAutoWakeReason) {
        return `TREZIRE AUTOMATĂ DIN SLEEP: ${this.sleepAutoWakeReason}`;
      }
      if (this.rfidState === "unauthorized") {
        return "ALERTĂ RFID RC522 — Cartelă neautorizată detectată!";
      }
      if (this.alarmActive) {
        return this.latestEvent ? this.latestEvent.message : "ALARMĂ SECURITATE ACTIVĂ";
      }
      if (this.isAirQualityWarning) {
        return `CALITATE AER SCĂZUTĂ (${Math.round(this.sensors.gas_level)} ppm > ${Math.round(this.airQualityThreshold)} ppm)`;
      }
      if (this.isTempHigh || this.isTempCold || this.isHumidityAlert) {
        return `AVERTIZARE CONFORT TERMIC — ${Number(this.sensors.temperature).toFixed(1)}°C / ${Number(this.sensors.humidity).toFixed(0)}%`;
      }
      return "";
    },

    // --- Events & Snapshots ---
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
      if (filename) this.confirmDeleteFilename = filename;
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
      } catch (_) {} finally {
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
      ].slice(0, 40);
    },

    // --- Admin Rule Accessors (Editable ONLY when adminUnlocked via RFID card) ---
    getRule(ruleId) {
      return this.rules.find((r) => r.id === ruleId) || null;
    },

    isRuleEnabled(ruleId) {
      const r = this.getRule(ruleId);
      return r ? Boolean(r.enabled) : false;
    },

    async toggleAdminRule(ruleId) {
      if (!this.adminUnlocked) {
        this.showToast("Scanează cartela RFID pe senzor pentru acces Admin");
        return;
      }
      const rule = this.getRule(ruleId);
      if (!rule) return;
      try {
        const updated = await this.apiFetch(`/api/rules/${encodeURIComponent(rule.id)}`, {
          method: "PUT",
          body: JSON.stringify({
            enabled: !rule.enabled,
            threshold: rule.threshold,
          }),
        });
        this.rules = this.rules.map((r) => (r.id === updated.id ? updated : r));
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async adjustAdminRuleThreshold(ruleId, delta, minVal = 0, maxVal = 1500) {
      if (!this.adminUnlocked) {
        this.showToast("Scanează cartela RFID pe senzor pentru acces Admin");
        return;
      }
      const rule = this.getRule(ruleId);
      if (!rule || rule.threshold === null || rule.threshold === undefined) return;
      const nextVal = Math.max(minVal, Math.min(maxVal, Number((rule.threshold + delta).toFixed(1))));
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

    adjustGasAutoThreshold(which, delta) {
      if (!this.adminUnlocked) {
        this.showToast("Scanează cartela RFID pe senzor pentru acces Admin");
        return;
      }
      if (which === "start") {
        const next = Math.max(
          Number(this.gasAutoStopThreshold) + 25,
          Math.min(1200, Number(this.gasAutoStartThreshold) + delta)
        );
        this.gasAutoStartThreshold = next;
      } else {
        const next = Math.max(
          50,
          Math.min(Number(this.gasAutoStartThreshold) - 25, Number(this.gasAutoStopThreshold) + delta)
        );
        this.gasAutoStopThreshold = next;
      }
      this.saveVentThresholdsStorage();
    },

    lockAdmin() {
      this.adminUnlocked = false;
      this.rfidState = "waiting";
      this.rfidStatusText = "Așteptare cartelă RFID";
      this.showToast("Acces Admin blocat");
    },

    // --- Networking & WebSocket ---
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
      } catch (_) {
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

    async applySnapshot(snap) {
      if (!snap) return;
      this.mode = snap.mode || "home";
      this.alarmActive = Boolean(snap.alarm_active);
      this.hardwareMode = snap.hardware_mode || "simulation";
      this.cameraBackend = snap.camera_backend || "synthetic";
      if (snap.sensors) this.sensors = { ...this.sensors, ...snap.sensors };
      if (snap.sensor_connection) {
        this.sensorConnection = snap.sensor_connection;
        this.sensorReceivedAt = performance.now();
        this.sensorNow = this.sensorReceivedAt;
      }
      if (snap.devices) this.devices = { ...this.devices, ...snap.devices };
      if (Array.isArray(snap.rules)) this.rules = snap.rules;
      if (Array.isArray(snap.recent_events)) this.backendEvents = snap.recent_events;
      if (snap.automation_settings) {
        this.automationSettings = snap.automation_settings;
        if (!this.settingsDirty) this.settingsForm = { ...snap.automation_settings };
      }
      this.doorTimeoutApplied = snap.door_unlock_seconds_applied ?? null;
      this.demoMode = Boolean(snap.demo_mode);
      this.effectiveSettings = snap.effective_automation_settings || snap.automation_settings || {};
    },

    async toggleDemoMode() {
      if (this.demoBusy || this.settingsBusy) return;
      this.demoBusy = true;
      try {
        const result = await this.apiFetch("/api/demo", {
          method: "PUT", body: JSON.stringify({ enabled: !this.demoMode }),
        });
        this.demoMode = result.enabled;
        this.effectiveSettings = result.effective_automation_settings;
        this.showToast(this.demoMode ? "Mod demonstrație activ" : "Mod normal activ");
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.demoBusy = false;
      }
    },

    async saveSettings() {
      if (this.settingsBusy) return;
      this.settingsBusy = true;
      try {
        const saved = await this.apiFetch("/api/settings", {
          method: "PUT",
          body: JSON.stringify(this.settingsForm),
        });
        this.automationSettings = saved;
        if (!this.demoMode) this.effectiveSettings = saved;
        else this.effectiveSettings = { ...this.effectiveSettings, gas_fan_off_seconds: saved.gas_fan_off_seconds };
        this.settingsForm = { ...saved };
        this.settingsDirty = false;
        this.showToast("Setările au fost salvate");
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.settingsBusy = false;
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

    // --- Remote PIN Authentication (only for remote external IPs if ENABLE_REMOTE_PIN=True) ---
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

    // --- Hardware Relay Actions ---
    async toggleDevice(deviceId) {
      await this.setDeviceState(deviceId, !this.devices[deviceId]);
    },

    async setDeviceState(deviceId, targetState, silent = false) {
      const nextState = Boolean(targetState);
      const prev = this.devices[deviceId];
      this.devices[deviceId] = nextState;
      try {
        const res = await this.apiFetch(`/api/devices/${encodeURIComponent(deviceId)}`, {
          method: "POST",
          body: JSON.stringify({ state: nextState }),
        });
        if (res.devices) this.devices = res.devices;
      } catch (err) {
        this.devices[deviceId] = prev;
        if (!silent) this.showToast(err.message);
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
        message: "SOS URGENȚĂ FAMILIE — Buton urgență apăsat!",
        snapshot_filename: snapFilename,
      });
      this.showToast("SOS activat!");
    },

    async resetAlarm() {
      try {
        await this.apiFetch("/api/alarm/reset", { method: "POST" });
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.alarmActive = false;
        this.sosActive = false;
        this.sleepAutoWakeReason = "";
        if (this.rfidState === "unauthorized") {
          this.rfidState = "waiting";
          this.rfidStatusText = "Așteptare cartelă RFID";
        }
        this.showToast("Alertă oprită");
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
        this.showToast("Captură salvată local");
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
  };
}
