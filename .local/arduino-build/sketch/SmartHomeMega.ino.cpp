#include <Arduino.h>
#line 1 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
#include <SPI.h>
#include <MFRC522.h>
#include <DHT.h>
#include <math.h>
#include <string.h>

#define DHTPIN 2
#define DHTTYPE DHT11
#define PIR_PIN 3
#define RELAY_PIN 4
#define GAS_PIN A0

// Enable only after wiring a physical reed switch. RFID is not a door contact.
// Connect the selected input to GND when the door is closed (INPUT_PULLUP).
#define DOOR_CONTACT_PIN -1

#define MEGA_SS_PIN 53
#define SS_PIN 48
#define RST_PIN 49

const byte RELAY_UNLOCKED = HIGH;
const byte RELAY_LOCKED = LOW;

const unsigned long RFID_INTERVAL_MS = 100;
const unsigned long CARD_ABSENCE_MS = 500;
unsigned long relockIntervalMs = 10000;
const unsigned long TELEMETRY_INTERVAL_MS = 500;
const unsigned long DHT_INTERVAL_MS = 2000;

const String AUTH_UID_1 = "D32CB70C";
const String AUTH_UID_2 = "23FF7CFA";

DHT dht(DHTPIN, DHTTYPE);
MFRC522 mfrc522(SS_PIN, RST_PIN);

String lastRfid = "NONE";
String presentUid = "";

bool doorUnlocked = false;
bool authorizedCardPresent = false;
bool relockPending = false;
bool livingLightOn = false;
bool hallwayLightOn = false;
unsigned long lightPatternStarted = 0;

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

#line 62 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
bool isAuthorizedUid(const String& uid);
#line 66 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
const char * getAuthStatus();
#line 70 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void setDoorUnlocked(bool unlocked);
#line 79 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
String getUidHex();
#line 94 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void sendRfidEvent(const String& uid, bool authorized);
#line 104 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void startRelockTimer(unsigned long now);
#line 111 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void handleRfid();
#line 175 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void handleRelockTimer();
#line 184 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void updateLightIndicator();
#line 197 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void setLightState(bool& light, bool enabled);
#line 205 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void processCommand(const char* command);
#line 245 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void handleSerialCommands();
#line 275 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void updateClimate();
#line 298 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void sendTelemetry();
#line 348 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void setup();
#line 373 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
void loop();
#line 62 "C:\\PROIECTE\\Hackatoane\\9decembrie\\Arduino\\SmartHomeMega\\SmartHomeMega.ino"
bool isAuthorizedUid(const String& uid) {
  return uid == AUTH_UID_1 || uid == AUTH_UID_2;
}

const char* getAuthStatus() {
  return doorUnlocked ? "UNLOCKED" : "LOCKED";
}

void setDoorUnlocked(bool unlocked) {
  doorUnlocked = unlocked;

  digitalWrite(
    RELAY_PIN,
    unlocked ? RELAY_UNLOCKED : RELAY_LOCKED
  );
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

void sendRfidEvent(const String& uid, bool authorized) {
  Serial.print(F("{\"rfid_uid\":\""));
  Serial.print(uid);
  Serial.print(F("\",\"access\":\""));
  Serial.print(authorized ? "GRANTED" : "DENIED");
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

      bool authorized = isAuthorizedUid(uid);
      authorizedCardPresent = authorized;

      if (authorized) {
        setDoorUnlocked(true);
        relockPending = false;
      } else {
        // Un card neautorizat nu prelungeste deblocarea.
        startRelockTimer(now);
      }

      sendRfidEvent(uid, authorized);
    }
    return;
  }

  // Confirmam absenta pentru a evita reactii la o citire ratata.
  if (presentUid.length() > 0 &&
      now - lastCardSeen >= CARD_ABSENCE_MS) {
    presentUid = "";
    authorizedCardPresent = false;
    startRelockTimer(now);
  }
}

void handleRelockTimer() {
  if (relockPending &&
      !authorizedCardPresent &&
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

void processCommand(const char* command) {
  if (strcmp(command, "LOCK") == 0) {
    setDoorUnlocked(false);
    relockPending = false;

    // Daca un card este deja prezent, nu deblocam din nou
    // pana nu este indepartat si apropiat din nou.
  } else if (strcmp(command, "UNLOCK") == 0) {
    setDoorUnlocked(true);
    relockPending = false;

    if (!authorizedCardPresent) {
      startRelockTimer(millis());
    }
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

  // RELAY_ON si RELAY_OFF sunt ignorate intentionat.
  // Acest releu apartine exclusiv incuietorii.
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
  digitalWrite(RELAY_PIN, RELAY_LOCKED);
  pinMode(RELAY_PIN, OUTPUT);

  // The shared L/D13 indicator represents the two logical lights during tests.
  digitalWrite(LED_BUILTIN, LOW);
  pinMode(LED_BUILTIN, OUTPUT);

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
  handleRfid();
  handleRelockTimer();
  updateClimate();
  sendTelemetry();
}

