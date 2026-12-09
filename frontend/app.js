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
    snapBusy: false,
    simBusy: false,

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
    events: [],

    deviceMeta: [
      { id: "living_light", label: "Living Light", zone: "Main Room", icon: "bulb" },
      { id: "hallway_light", label: "Hallway Light", zone: "Entryway", icon: "lamp" },
      { id: "fan_relay", label: "Vent Fan", zone: "Climate", icon: "fan" },
      { id: "door_lock", label: "Front Door", zone: "Main Lock", icon: "lock" },
    ],

    async init() {
      this.updateClock();
      setInterval(() => this.updateClock(), 1000);
      await this.checkAuthAndConnect();
    },

    switchTab(tab) {
      if (this.activeTab === tab) return;
      this.activeTab = tab;
      if (tab === "dashboard" || tab === "camera") {
        this.videoStreamKey = Date.now();
      }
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

    getRuleThreshold(ruleId, fallback) {
      const found = this.rules.find((r) => r.id === ruleId);
      if (found && found.threshold !== null && found.threshold !== undefined) {
        return Number(found.threshold);
      }
      return fallback;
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

    get isGasHigh() {
      return Number(this.sensors.gas_level) >= this.gasThreshold;
    },

    get tempBadgeText() {
      const t = Number(this.sensors.temperature);
      if (t >= this.tempThreshold) return "Warm";
      if (t < 18) return "Cool";
      return "OK";
    },

    get humidityBadgeText() {
      const h = Number(this.sensors.humidity);
      if (h > 70) return "High";
      if (h < 30) return "Dry";
      return "RH";
    },

    get gasBadgeText() {
      const g = Number(this.sensors.gas_level);
      if (g >= this.gasThreshold) return "Alert";
      if (g >= this.gasThreshold * 0.75) return "Watch";
      return "Clean";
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
        return active ? "LOCKED" : "OPEN";
      }
      return active ? "ON" : "OFF";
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
      if (snap.devices) this.devices = { ...this.devices, ...snap.devices };
      if (Array.isArray(snap.rules)) this.rules = snap.rules;
      if (Array.isArray(snap.recent_events)) this.events = snap.recent_events;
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
        const labels = { home: "Acasă (Home)", away: "Plecat (Away)", night: "Noapte (Night)" };
        this.showToast(`Mode: ${labels[newMode] || newMode.toUpperCase()}`);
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
      if (this.snapBusy) return;
      this.snapBusy = true;
      try {
        const res = await this.apiFetch("/api/camera/snapshot", { method: "POST" });
        if (res && res.event) {
          const exists = this.events.some((e) => e.id === res.event.id);
          if (!exists) {
            this.events = [res.event, ...this.events].slice(0, 50);
          }
        }
        this.showToast("Snapshot captured");
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.snapBusy = false;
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
      if (this.simBusy) return;
      this.simBusy = true;
      try {
        const res = await this.apiFetch("/api/simulate", {
          method: "POST",
          body: JSON.stringify({ event: eventType }),
        });
        if (res && res.sensors) {
          this.sensors = { ...this.sensors, ...res.sensors };
        }
        this.showToast(`Simulated: ${eventType.replace("_", " ")}`);
      } catch (err) {
        this.showToast(err.message);
      } finally {
        this.simBusy = false;
      }
    },
  };
}
