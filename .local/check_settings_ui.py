"""Exercise the actual Alpine UI with mocked API responses in headless Chrome."""
import html
import json
import re
import subprocess
import uuid
from pathlib import Path

root = Path(__file__).resolve().parents[1]
page = (root / "frontend/index.html").read_text(encoding="utf-8")
base = (root / "frontend").as_uri()
page = page.replace('src="/', f'src="{base}/').replace('href="/', f'href="{base}/')
mock = r'''<script>
const defaults = { hallway_home_seconds:60, hallway_night_seconds:30, hallway_away_seconds:30, hallway_manual_off_seconds:30, door_unlock_seconds:10, gas_fan_off_seconds:8 };
let lastSaved = null;
const snapshot = {
 mode:'home', alarm_active:false, hardware_mode:'raspberry_pi', camera_backend:'synthetic',
 sensors:{temperature:24,humidity:50,gas_level:120,motion_detected:false,door_open:null},
 sensor_connection:{source:'arduino',connected:true,telemetry_age_seconds:0,sensor_age_seconds:{temperature:0,humidity:0,gas_level:0,motion_detected:0,door_open:null}},
 devices:{living_light:false,hallway_light:false,fan_relay:false,door_lock:true}, rules:[], recent_events:[],
 automation_settings:defaults, door_unlock_seconds_applied:10
};
window.fetch = async (path, options={}) => {
 let payload = path === '/api/auth/status' ? {remote_pin_enabled:false,is_local:true,authenticated:true} : snapshot;
 if (path === '/api/settings' && options.method === 'PUT') {lastSaved=JSON.parse(options.body);payload=lastSaved;}
 if (path === '/api/demo') {
  const enabled=JSON.parse(options.body).enabled;
  payload={enabled,effective_automation_settings:enabled ? {...defaults,hallway_home_seconds:10,hallway_night_seconds:5,hallway_away_seconds:5,hallway_manual_off_seconds:0,door_unlock_seconds:5} : (lastSaved || defaults)};
 }
 return {ok:true,status:200,json:async()=>payload};
};
window.WebSocket = class {
 constructor() {setTimeout(()=>{if(this.onopen)this.onopen();},0);}
 close() {}
};
</script>'''
test = r'''<script>
setTimeout(async()=>{
 const pre=document.createElement('pre');pre.id='ui-smoke-result';document.body.appendChild(pre);
 const results=[];
 const check=(name,value)=>{results.push({name,passed:!!value});pre.textContent=JSON.stringify(results);if(!value)throw new Error(name);};
 try {
  const state=Alpine.$data(document.querySelector('[x-data]'));
  state.activeTab='rules';await Alpine.nextTick();
  const inputs=[...document.querySelectorAll('form input[type="number"]')];
  check('six timing controls rendered',inputs.length===6);
  const fanInput=inputs[5];
  check('fan default loaded',fanInput.value==='8');
  const input=inputs[4];
  check('door timeout loaded from server',input.value==='10');
  check('door limits set',input.min==='1' && input.max==='120');
  input.value='25';input.dispatchEvent(new Event('input',{bubbles:true}));await Alpine.nextTick();
  check('input is numeric and dirty',state.settingsForm.door_unlock_seconds===25 && state.settingsDirty);
  state.applySnapshot({...snapshot,automation_settings:{...defaults,door_unlock_seconds:11}});await Alpine.nextTick();
  check('state broadcasts preserve unsaved input',input.value==='25');
  await state.saveSettings();await Alpine.nextTick();
  check('save sends complete numeric form',lastSaved.door_unlock_seconds===25 && Object.keys(lastSaved).length===6);
  check('saved form is clean',!state.settingsDirty && !state.settingsBusy);
  state.applySnapshot({...snapshot,automation_settings:lastSaved,door_unlock_seconds_applied:25});await Alpine.nextTick();
  check('hardware confirmation is displayed',document.body.innerText.includes('confirmat: 25 s'));
  const toggle=[...document.querySelectorAll('button')].find(button=>button.getAttribute('@click')==='toggleDemoMode()');
  check('test mode control exists',!!toggle);
  toggle.click();await new Promise(r=>setTimeout(r,20));await Alpine.nextTick();
  check('test mode activated',state.demoMode && state.effectiveSettings.hallway_manual_off_seconds===0);
  check('test mode uses 5s door timeout',state.effectiveSettings.door_unlock_seconds===5);
  check('normal settings retained and inputs disabled',state.settingsForm.door_unlock_seconds===25 && input.disabled);
  check('pressed state accessible',toggle.getAttribute('aria-pressed')==='true');
  check('fan timing remains editable in test mode',!fanInput.disabled);
  fanInput.value='3';fanInput.dispatchEvent(new Event('input',{bubbles:true}));await Alpine.nextTick();
  const saveButton=document.querySelector('form button[type=submit]');
  check('save enabled for test-mode fan edit',!saveButton.disabled);
  await state.saveSettings();await Alpine.nextTick();
  check('fan timing saved in test mode',lastSaved.gas_fan_off_seconds===3 && state.effectiveSettings.gas_fan_off_seconds===3);
  state.applySnapshot({...snapshot,demo_mode:true,automation_settings:lastSaved,effective_automation_settings:state.effectiveSettings,door_unlock_seconds_applied:5});await Alpine.nextTick();
  check('effective hardware confirmation displayed in test mode',document.body.innerText.includes('confirmat: 5 s'));
  toggle.click();await new Promise(r=>setTimeout(r,20));await Alpine.nextTick();
  check('test mode restores saved timing',!state.demoMode && state.effectiveSettings.door_unlock_seconds===25 && !input.disabled);
 } catch(error) {results.push({error:String(error),passed:false});}
 pre.textContent=JSON.stringify(results);
},800);
</script>'''
page = page.replace("<head>", "<head>" + mock, 1).replace("</body>", test + "</body>")
target = root / ".local/settings_ui_smoke.html"
target.write_text(page, encoding="utf-8")
chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
result = subprocess.run([
    chrome, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--allow-file-access-from-files", "--disable-background-networking",
    "--user-data-dir=" + str(root / (".local/chrome-ui-" + uuid.uuid4().hex)),
    "--virtual-time-budget=10000", "--dump-dom", target.as_uri(),
], capture_output=True, timeout=40)
output = result.stdout.decode("utf-8", errors="replace")
(root / ".local/settings_ui_dump.html").write_text(output,encoding="utf-8")
match = re.search(r'<pre id="ui-smoke-result">(.*?)</pre>', output, re.S)
if not match:
    print("Chrome exit:", result.returncode, "DOM bytes:", len(output))
    print(result.stderr.decode("utf-8", errors="replace")[-1800:])
    raise SystemExit("UI check did not produce results")
checks = json.loads(html.unescape(match.group(1)))
print(json.dumps(checks, ensure_ascii=False))
raise SystemExit(0 if checks and checks[-1].get("name") == "test mode restores saved timing" and all(check.get("passed") for check in checks) else 1)
