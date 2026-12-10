/**
 * Network-agnostic Alpine.js controller for the Smart Home Kiosk & Mobile UI.
 * Uses relative /api/... paths and derives ws:/wss: dynamically from window.location.
 */
function smartHomeApp() {
  return {
    // Navigation & UI state
    activeTab: "dashboard",
    clockText: "--:--",
    toastMessage: "",
    toastTimer: null,
    lightboxSnapshot: null,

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
    sensorTimer: null,
    clockTimer: null,

    // System state synced from backend SystemSnapshot
    mode: "home",
    alarmActive: false,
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
    events: [],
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

    deviceMeta: [
      { id: "living_light", label: "Living Light", zone: "Main Room", icon: "bulb" },
      { id: "hallway_light", label: "Hallway Light", zone: "Entryway", icon: "lamp" },
      { id: "fan_relay", label: "Ventilation Fan", zone: "Climate", icon: "fan" },
      { id: "door_lock", label: "Front Door Lock", zone: "Security", icon: "lock" },
    ],

    async init() {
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

    updateClock() {
      const now = new Date();
      this.clockText = now.toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      });
    },

    get videoFeedUrl() {
      if (!this.authenticated) return "";
      return `/video_feed?v=${this.videoStreamKey}`;
    },

    get unackedCount() {
      return this.events.filter((e) => !e.acknowledged).length;
    },

    get latestEvent() {
      return this.events.length > 0 ? this.events[0] : null;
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
        this.showToast("Unable to reach server");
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
      if (snap.sensors) this.sensors = { ...this.sensors, ...snap.sensors };
      if (snap.sensor_connection) {
        this.sensorConnection = snap.sensor_connection;
        this.sensorReceivedAt = performance.now();
        this.sensorNow = this.sensorReceivedAt;
      }
      if (snap.devices) this.devices = { ...this.devices, ...snap.devices };
      if (Array.isArray(snap.rules)) this.rules = snap.rules;
      if (Array.isArray(snap.recent_events)) this.events = snap.recent_events;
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
            const exists = this.events.some((e) => e.id === msg.data.id);
            if (!exists) {
              this.events = [msg.data, ...this.events].slice(0, 50);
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

    // --- PIN Keypad Actions ---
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
          this.pinError = err.detail || "Invalid PIN";
          this.pinInput = "";
          return;
        }
        this.authenticated = true;
        this.pinInput = "";
        this.videoStreamKey = Date.now();
        await this.fetchInitialStatus();
        this.connectWebSocket();
      } catch (_) {
        this.pinError = "Connection error";
      } finally {
        this.pinBusy = false;
      }
    },

    async logout() {
      await fetch("/api/logout", { method: "POST", credentials: "same-origin" });
      this.authenticated = false;
      this.disconnectWebSocket();
    },

    // --- Control Actions ---
    async setMode(newMode) {
      try {
        const res = await this.apiFetch("/api/mode", {
          method: "POST",
          body: JSON.stringify({ mode: newMode }),
        });
        this.mode = res.mode;
        this.alarmActive = Boolean(res.alarm_active);
        this.showToast(`Mode: ${newMode.toUpperCase()}`);
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async toggleDevice(deviceId) {
      const nextState = !this.devices[deviceId];
      // Optimistic toggle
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

    async resetAlarm() {
      try {
        await this.apiFetch("/api/alarm/reset", { method: "POST" });
        this.alarmActive = false;
        this.showToast("Alarm silenced");
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async toggleRule(rule) {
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
      try {
        await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        this.showToast("Snapshot captured");
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async ackAllEvents() {
      try {
        await this.apiFetch("/api/events/ack", { method: "POST" });
        this.events = this.events.map((e) => ({ ...e, acknowledged: true }));
        this.showToast("Events acknowledged");
      } catch (err) {
        this.showToast(err.message);
      }
    },

    async triggerSim(eventType) {
      try {
        await this.apiFetch("/api/simulate", {
          method: "POST",
          body: JSON.stringify({ event: eventType }),
        });
        this.showToast(`Simulated: ${eventType}`);
      } catch (err) {
        this.showToast(err.message);
      }
    },
  };
}
