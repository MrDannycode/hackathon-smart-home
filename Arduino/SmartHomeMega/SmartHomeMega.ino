#include <SPI.h>
#include <MFRC522.h>
#include <DHT.h>
#include <math.h>
#include <string.h>

#define DHTPIN 2
#define DHTTYPE DHT11
#define PIR_PIN 3
#define FAN_RELAY_PIN 7
// Releul de pe D4 (lampa de pe hol) este acum lampa de ALERTA: clipeste cat
// timp alarma este activa. Inainte era actionat de deblocarea usii.
#define ALARM_LAMP_PIN 4
// Incuietoarea ramane logica (stare raportata, cronometru de reincuiere),
// fara iesire fizica. Confirmarea deblocarii se face acum audio, pe boxa.
// Pune un pin (ex. 5) daca legi din nou un releu separat pentru incuietoare.
#define DOOR_RELAY_PIN -1
#define GAS_PIN A0

// Enable only after wiring a physical reed switch. RFID is not a door contact.
// Connect the selected input to GND when the door is closed (INPUT_PULLUP).
#define DOOR_CONTACT_PIN -1

#define MEGA_SS_PIN 53
#define SS_PIN 48
#define RST_PIN 49

const byte RELAY_UNLOCKED = HIGH;
const byte RELAY_LOCKED = LOW;
// Multe module releu sunt active pe LOW: schimba in LOW daca lampa
// sta aprinsa cand ar trebui sa fie stinsa.
const byte ALARM_LAMP_ON_LEVEL = HIGH;
const byte ALARM_LAMP_OFF_LEVEL = (ALARM_LAMP_ON_LEVEL == HIGH) ? LOW : HIGH;
// Clipire lenta, prietenoasa cu releul si cu becul: 800 ms aprins, 800 ms
// stins (~37 comutari/minut). Creste valoarea daca vrei clipire mai rara.
const unsigned long ALARM_LAMP_HALF_PERIOD_MS = 800;

const unsigned long RFID_INTERVAL_MS = 100;
const unsigned long CARD_ABSENCE_MS = 500;
unsigned long relockIntervalMs = 10000;
const unsigned long TELEMETRY_INTERVAL_MS = 500;
const unsigned long DHT_INTERVAL_MS = 2000;

const String ADMIN_UID = "D32CB70C";
const String DOOR_UID = "23FF7CFA";

DHT dht(DHTPIN, DHTTYPE);
MFRC522 mfrc522(SS_PIN, RST_PIN);

String lastRfid = "NONE";
String presentUid = "";

bool doorUnlocked = false;
bool fanRelayOn = false;
bool doorCardPresent = false;
bool alarmLampActive = false;
unsigned long alarmLampStarted = 0;
bool relockPending = false;
bool livingLightOn = false;
bool hallwayLightOn = false;
unsigned long lightPatternStarted = 0;

// Dedicated active-HIGH LED outputs; separate from the door relay and D13.
struct RoomLight {
  const char* deviceId;
  const char* commandOn;
  const char* commandOff;
  byte pin;
  bool enabled;
};

RoomLight roomLights[] = {
  {"kitchen_light", "KITCHEN_LIGHT_ON", "KITCHEN_LIGHT_OFF", 8, false},
  {"bedroom_light", "BEDROOM_LIGHT_ON", "BEDROOM_LIGHT_OFF", 9, false},
  {"front_light", "FRONT_LIGHT_ON", "FRONT_LIGHT_OFF", 10, false},
  {"garden_light", "GARDEN_LIGHT_ON", "GARDEN_LIGHT_OFF", 11, false},
};
const byte ROOM_LIGHT_COUNT = sizeof(roomLights) / sizeof(roomLights[0]);

unsigned long lastRfidPoll = 0;
unsigned long lastCardSeen = 0;
unsigned long relockStarted = 0;
unsigned long lastTelemetry = 0;
unsigned long lastDhtRead = 0;

// Transport placeholders only: validity is false until a successful DHT read.
float temperature = 0.0;
float humidity = 0.0;
bool climateValid = false;
unsigned long lastValidClimate = 0;

char commandBuffer[32];
byte commandLength = 0;
bool commandOverflow = false;

const char* getAuthStatus() {
  return doorUnlocked ? "UNLOCKED" : "LOCKED";
}

void setDoorUnlocked(bool unlocked) {
  doorUnlocked = unlocked;
#if DOOR_RELAY_PIN >= 0
  digitalWrite(DOOR_RELAY_PIN, unlocked ? RELAY_UNLOCKED : RELAY_LOCKED);
#endif
}

String getUidHex() {
  String uid;
  uid.reserve(20);

  for (byte i = 0; i < mfrc522.uid.size; i++) {
    if (mfrc522.uid.uidByte[i] < 0x10) {
      uid += "0";
    }
    uid += String(mfrc522.uid.uidByte[i], HEX);
  }

  uid.toUpperCase();
  return uid;
}

void sendRfidEvent(const String& uid, const char* access) {
  Serial.print(F("{\"rfid_uid\":\""));
  Serial.print(uid);
  Serial.print(F("\",\"access\":\""));
  Serial.print(access);
  Serial.print(F("\",\"auth\":\""));
  Serial.print(getAuthStatus());
  Serial.println(F("\"}"));
}

void startRelockTimer(unsigned long now) {
  if (doorUnlocked && !relockPending) {
    relockStarted = now;
    relockPending = true;
  }
}

void handleRfid() {
  unsigned long now = millis();

  if (now - lastRfidPoll < RFID_INTERVAL_MS) {
    return;
  }
  lastRfidPoll = now;

  byte atqa[2];
  byte atqaSize = sizeof(atqa);

  // WUPA detecteaza si cardurile puse anterior in HALT.
  MFRC522::StatusCode status =
    mfrc522.PICC_WakeupA(atqa, &atqaSize);

  bool cardRead = false;
  String uid;

  if (status == MFRC522::STATUS_OK ||
      status == MFRC522::STATUS_COLLISION) {
    if (mfrc522.PICC_ReadCardSerial()) {
      uid = getUidHex();
      cardRead = true;

      mfrc522.PICC_HaltA();
      mfrc522.PCD_StopCrypto1();
    }
  }

  now = millis();

  if (cardRead) {
    lastCardSeen = now;

    // Un eveniment doar la apropiere sau schimbarea cardului.
    if (uid != presentUid) {
      presentUid = uid;
      lastRfid = uid;

      bool admin = uid == ADMIN_UID;
      doorCardPresent = !admin && uid == DOOR_UID;

      if (doorCardPresent) {
        setDoorUnlocked(true);
        relockPending = false;
      } else {
        // Cronometrul începe când cardul pentru ușă nu mai este prezent.
        startRelockTimer(now);
      }

      const char* access = doorCardPresent ? "GRANTED" : "DENIED";
      sendRfidEvent(uid, admin ? "ADMIN_GRANTED" : access);
    }
    return;
  }

  // Confirmam absenta pentru a evita reactii la o citire ratata.
  if (presentUid.length() > 0 &&
      now - lastCardSeen >= CARD_ABSENCE_MS) {
    presentUid = "";
    doorCardPresent = false;
    startRelockTimer(now);
  }
}

void handleRelockTimer() {
  if (relockPending &&
      !doorCardPresent &&
      millis() - relockStarted >= relockIntervalMs) {
    setDoorUnlocked(false);
    relockPending = false;
  }
}

void updateLightIndicator() {
  // Keep the logical light states separate from the instantaneous LED level.
  // One 200 ms pulse = living; two pulses = hallway; both = steady light.
  bool ledOn = false;
  if (livingLightOn && hallwayLightOn) {
    ledOn = true;
  } else if (livingLightOn || hallwayLightOn) {
    unsigned long phase = (millis() - lightPatternStarted) % 2000UL;
    ledOn = phase < 200UL || (hallwayLightOn && phase >= 400UL && phase < 600UL);
  }
  digitalWrite(LED_BUILTIN, ledOn ? HIGH : LOW);
}

void setLightState(bool& light, bool enabled) {
  if (light != enabled) {
    light = enabled;
    lightPatternStarted = millis();
  }
  updateLightIndicator();
}

bool handleRoomLightCommand(const char* command) {
  for (byte i = 0; i < ROOM_LIGHT_COUNT; i++) {
    RoomLight& light = roomLights[i];
    if (strcmp(command, light.commandOn) == 0) {
      light.enabled = true;
    } else if (strcmp(command, light.commandOff) == 0) {
      light.enabled = false;
    } else {
      continue;
    }
    digitalWrite(light.pin, light.enabled ? HIGH : LOW);
    return true;
  }
  return false;
}

void setAlarmLamp(bool active) {
  if (alarmLampActive != active) {
    alarmLampActive = active;
    alarmLampStarted = millis();
  }
}

void updateAlarmLamp() {
  // Fara delay(): faza clipirii este calculata din millis().
  bool on = false;
  if (alarmLampActive) {
    unsigned long phase = (millis() - alarmLampStarted) % (2UL * ALARM_LAMP_HALF_PERIOD_MS);
    on = phase < ALARM_LAMP_HALF_PERIOD_MS;
  }
  digitalWrite(ALARM_LAMP_PIN, on ? ALARM_LAMP_ON_LEVEL : ALARM_LAMP_OFF_LEVEL);
}

void setFanRelay(bool enabled) {
  fanRelayOn = enabled;
  digitalWrite(FAN_RELAY_PIN, enabled ? HIGH : LOW);
}

void processCommand(const char* command) {
  if (handleRoomLightCommand(command)) return;
  if (strcmp(command, "LOCK") == 0) {
    setDoorUnlocked(false);
    relockPending = false;

    // Daca un card este deja prezent, nu deblocam din nou
    // pana nu este indepartat si apropiat din nou.
  } else if (strcmp(command, "UNLOCK") == 0) {
    setDoorUnlocked(true);
    relockPending = false;

    if (!doorCardPresent) {
      startRelockTimer(millis());
    }
  } else if (strcmp(command, "ALARM_LAMP_ON") == 0) {
    setAlarmLamp(true);
  } else if (strcmp(command, "ALARM_LAMP_OFF") == 0) {
    setAlarmLamp(false);
  } else if (strcmp(command, "RELAY_ON") == 0) {
    setFanRelay(true);
  } else if (strcmp(command, "RELAY_OFF") == 0) {
    setFanRelay(false);
  } else if (strcmp(command, "LIVING_LIGHT_ON") == 0) {
    setLightState(livingLightOn, true);
  } else if (strcmp(command, "LIVING_LIGHT_OFF") == 0) {
    setLightState(livingLightOn, false);
  } else if (strcmp(command, "HALLWAY_LIGHT_ON") == 0) {
    setLightState(hallwayLightOn, true);
  } else if (strcmp(command, "HALLWAY_LIGHT_OFF") == 0) {
    setLightState(hallwayLightOn, false);
  } else if (strncmp(command, "DOOR_TIMEOUT=", 13) == 0) {
    // Validate the entire value; never interpret an invalid value as zero.
    const char* value = command + 13;
    unsigned int seconds = 0;
    byte digits = 0;
    while (*value) {
      if (*value < '0' || *value > '9' || ++digits > 3) return;
      seconds = seconds * 10 + (*value++ - '0');
    }
    if (digits > 0 && seconds >= 1 && seconds <= 120) {
      relockIntervalMs = (unsigned long)seconds * 1000UL;
    }
  }

  // RELAY_ON/OFF control ventilation on D7, independently of the lock.
}

void handleSerialCommands() {
  // Limita pe iteratie pentru a permite si celelalte operatii.
  byte processed = 0;

  while (Serial.available() > 0 && processed < 64) {
    char c = (char)Serial.read();
    processed++;

    if (c == '\r') {
      continue;
    }

    if (c == '\n') {
      if (!commandOverflow) {
        commandBuffer[commandLength] = '\0';
        processCommand(commandBuffer);
      }

      commandLength = 0;
      commandOverflow = false;
    } else if (!commandOverflow) {
      if (commandLength < sizeof(commandBuffer) - 1) {
        commandBuffer[commandLength++] = c;
      } else {
        commandOverflow = true;
      }
    }
  }
}

void updateClimate() {
  unsigned long now = millis();

  if (now - lastDhtRead < DHT_INTERVAL_MS) {
    return;
  }
  lastDhtRead = now;

  float newTemperature = dht.readTemperature();
  float newHumidity = dht.readHumidity();

  if (isfinite(newTemperature) && isfinite(newHumidity) &&
      newTemperature >= 0 && newTemperature <= 50 &&
      newHumidity >= 20 && newHumidity <= 90) {
    temperature = roundf(newTemperature * 10.0f) / 10.0f;
    humidity = roundf(newHumidity * 10.0f) / 10.0f;
    climateValid = true;
    lastValidClimate = millis();
  }
  // Failed reads do not refresh lastValidClimate. Keep the last real sample
  // for the 5-second grace period, then explicitly mark it unavailable.
}

void sendTelemetry() {
  unsigned long now = millis();

  if (now - lastTelemetry < TELEMETRY_INTERVAL_MS) {
    return;
  }
  lastTelemetry = now;

  int gas = analogRead(GAS_PIN);
  int pir = digitalRead(PIR_PIN);

  // Gazul nu comanda releul incuietorii.
  int checksum =
    ((int)temperature + (int)humidity + gas + pir) ^ 0x5A;

  Serial.print(F("{\"temp\":"));
  Serial.print(temperature, 1);
  Serial.print(F(",\"hum\":"));
  Serial.print(humidity, 1);
  Serial.print(F(",\"gas\":"));
  Serial.print(gas);
  Serial.print(F(",\"pir\":"));
  Serial.print(pir);
  Serial.print(F(",\"rfid\":\""));
  Serial.print(lastRfid);
  Serial.print(F("\",\"auth\":\""));
  Serial.print(getAuthStatus());
  Serial.print(F("\",\"sig\":"));
  Serial.print(checksum);
  unsigned long climateAge = millis() - lastValidClimate;
  bool valid = climateValid && climateAge < 5000;
  Serial.print(F(",\"temp_valid\":"));
  Serial.print(valid ? F("true") : F("false"));
  Serial.print(F(",\"hum_valid\":"));
  Serial.print(valid ? F("true") : F("false"));
  Serial.print(F(",\"climate_age_ms\":"));
  Serial.print(climateAge);
  Serial.print(F(",\"living_light\":"));
  Serial.print(livingLightOn ? F("true") : F("false"));
  Serial.print(F(",\"hallway_light\":"));
  Serial.print(hallwayLightOn ? F("true") : F("false"));
  Serial.print(F(",\"fan_relay\":"));
  Serial.print(fanRelayOn ? F("true") : F("false"));
  for (byte i = 0; i < ROOM_LIGHT_COUNT; i++) {
    Serial.print(F(",\""));
    Serial.print(roomLights[i].deviceId);
    Serial.print(F("\":"));
    Serial.print(roomLights[i].enabled ? F("true") : F("false"));
  }
  Serial.print(F(",\"alarm_lamp\":"));
  Serial.print(alarmLampActive ? F("true") : F("false"));
  Serial.print(F(",\"door_unlock_seconds\":"));
  Serial.print(relockIntervalMs / 1000UL);
#if DOOR_CONTACT_PIN >= 0
  Serial.print(F(",\"door_open\":"));
  Serial.print(digitalRead(DOOR_CONTACT_PIN) == HIGH ? F("true") : F("false"));
#endif
  Serial.println(F("}"));
}

void setup() {
  // Stabilim starea initiala inainte de activarea iesirii.
#if DOOR_RELAY_PIN >= 0
  digitalWrite(DOOR_RELAY_PIN, RELAY_LOCKED);
  pinMode(DOOR_RELAY_PIN, OUTPUT);
#endif

  // Active-HIGH LED representing the ventilation relay; OFF after reset.
  digitalWrite(FAN_RELAY_PIN, LOW);
  pinMode(FAN_RELAY_PIN, OUTPUT);

  // Lampa de alerta este stinsa dupa pornire sau reset.
  digitalWrite(ALARM_LAMP_PIN, ALARM_LAMP_OFF_LEVEL);
  pinMode(ALARM_LAMP_PIN, OUTPUT);

  // The shared L/D13 indicator represents the two logical lights during tests.
  digitalWrite(LED_BUILTIN, LOW);
  pinMode(LED_BUILTIN, OUTPUT);

  for (byte i = 0; i < ROOM_LIGHT_COUNT; i++) {
    digitalWrite(roomLights[i].pin, LOW);
    pinMode(roomLights[i].pin, OUTPUT);
  }

  pinMode(PIR_PIN, INPUT);
#if DOOR_CONTACT_PIN >= 0
  pinMode(DOOR_CONTACT_PIN, INPUT_PULLUP);
#endif

  pinMode(MEGA_SS_PIN, OUTPUT);
  digitalWrite(MEGA_SS_PIN, HIGH);

  Serial.begin(115200);
  SPI.begin();
  mfrc522.PCD_Init();
  dht.begin();

  Serial.println(F("{\"status\":\"rfid_ready\"}"));
}

void loop() {
  handleSerialCommands();
  updateLightIndicator();
  updateAlarmLamp();
  handleRfid();
  handleRelockTimer();
  updateClimate();
  sendTelemetry();
}
