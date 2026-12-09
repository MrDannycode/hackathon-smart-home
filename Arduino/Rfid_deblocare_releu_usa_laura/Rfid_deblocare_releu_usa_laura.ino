#include <SPI.h>
#include <MFRC522.h>
#include <DHT.h>

#define DHTPIN 2
#define DHTTYPE DHT11     // Schimbă în DHT22 dacă senzorul este alb
#define PIR_PIN 3
#define RELAY_PIN 4       // Încuietoare (releu)
#define BUZZER_PIN 5      // Buzzer sunet apropiere / deblocare / îndepărtare / blocare
#define GAS_PIN A0

// Pe Arduino Mega 2560: SCK = 52, MISO = 50, MOSI = 51, Mega SS default = 53
#define MEGA_SS_PIN 53
#define SS_PIN 48         // SDA / SS al modulului RFID
#define RST_PIN 49        // RST al modulului RFID

// Schimbă pe true dacă modulul tău de releu este ACTIVE LOW
const bool RELAY_ACTIVE_LOW = false;

DHT dht(DHTPIN, DHTTYPE);
MFRC522 mfrc522(SS_PIN, RST_PIN);

// UID-urile autorizate (cartela și brelocul testate)
const String AUTH_UID_1 = "D32CB70C";
const String AUTH_UID_2 = "23FF7CFA";

String activeRfid = "NONE";
String authStatus = "LOCKED";

// Durata deblocării încuietorii: 30 secunde
const unsigned long LOCK_DURATION_MS = 5000;
bool doorUnlocked = false;
unsigned long unlockStartTime = 0;

// Detecție o singură dată la apropiere + resetare la îndepărtare
bool cardPresent = false;
String lastAnnouncedUid = "";
unsigned long lastSeenTime = 0;
const unsigned long CARD_REMOVED_TIMEOUT_MS = 250;

// Buzzer non-blocant (fără delay)
bool buzzerActive = false;
unsigned long buzzerEndTime = 0;

// Interval trimitere telemetrie senzori (fără delay blocant)
const unsigned long TELEMETRY_INTERVAL_MS = 500;
unsigned long lastTelemetryTime = 0;

void setLockRelay(bool unlocked) {
  doorUnlocked = unlocked;
  authStatus = unlocked ? "UNLOCKED" : "LOCKED";
  if (RELAY_ACTIVE_LOW) {
    digitalWrite(RELAY_PIN, unlocked ? LOW : HIGH);
  } else {
    digitalWrite(RELAY_PIN, unlocked ? HIGH : LOW);
  }
}

void triggerTone(unsigned int freq, unsigned long durationMs) {
  tone(BUZZER_PIN, freq);
  buzzerActive = true;
  buzzerEndTime = millis() + durationMs;
}

void updateBuzzer() {
  if (buzzerActive && (long)(millis() - buzzerEndTime) >= 0) {
    noTone(BUZZER_PIN);
    buzzerActive = false;
  }
}

bool isAuthorizedUid(const String& uid) {
  return (uid == AUTH_UID_1 || uid == AUTH_UID_2);
}

String getUidHex() {
  String uid = "";
  for (byte i = 0; i < mfrc522.uid.size; i++) {
    if (mfrc522.uid.uidByte[i] < 0x10) {
      uid += "0";
    }
    uid += String(mfrc522.uid.uidByte[i], HEX);
  }
  uid.toUpperCase();
  return uid;
}

void unlockDoor30s(unsigned long now) {
  unlockStartTime = now;
  setLockRelay(true);
  triggerTone(2000, 180); // Sunet la deblocare / apropiere card autorizat
}

void lockDoorWithSound() {
  setLockRelay(false);
  triggerTone(900, 220);  // Sunet la blocarea încuietorii
}

void handleDoorTimer(unsigned long now) {
  if (doorUnlocked && (now - unlockStartTime >= LOCK_DURATION_MS)) {
    lockDoorWithSound();
  }
}

void handleRfid() {
  unsigned long now = millis();

  // La îndepărtarea cardului: sunet scurt și revenire la "NONE" fără spam
  if (cardPresent && (now - lastSeenTime > CARD_REMOVED_TIMEOUT_MS)) {
    cardPresent = false;
    activeRfid = "NONE";
    lastAnnouncedUid = "";
    triggerTone(1200, 120); // Sunet la îndepărtarea cardului
  }

  byte bufferATQA[2];
  byte bufferSize = sizeof(bufferATQA);
  MFRC522::StatusCode status = mfrc522.PICC_WakeupA(bufferATQA, &bufferSize);

  if (status != MFRC522::STATUS_OK && status != MFRC522::STATUS_COLLISION) {
    return;
  }

  if (!mfrc522.PICC_ReadCardSerial()) {
    return;
  }

  String uid = getUidHex();
  now = millis();
  lastSeenTime = now;
  activeRfid = uid;

  // Trimitem evenimentul o singură dată la apropiere (sau dacă se schimbă tag-ul)
  if (!cardPresent || uid != lastAnnouncedUid) {
    cardPresent = true;
    lastAnnouncedUid = uid;

    if (isAuthorizedUid(uid)) {
      unlockDoor30s(now);
    } else {
      authStatus = "INTRUDER_ALERT";
      triggerTone(450, 350); // Sunet avertisment card neautorizat
    }

    Serial.print("{\"rfid_uid\":\"");
    Serial.print(uid);
    Serial.print("\",\"auth\":\"");
    Serial.print(authStatus);
    Serial.print("\",\"lock_sec\":");
    Serial.print(doorUnlocked ? (LOCK_DURATION_MS / 1000) : 0);
    Serial.println("}");
  }

  mfrc522.PICC_HaltA();
  mfrc522.PCD_StopCrypto1();
}

void setup() {
  Serial.begin(115200);

  // Pe Mega 2560, pinul 53 trebuie setat ca OUTPUT pentru SPI Master
  pinMode(MEGA_SS_PIN, OUTPUT);
  digitalWrite(MEGA_SS_PIN, HIGH);

  SPI.begin();
  mfrc522.PCD_Init();
  dht.begin();

  pinMode(PIR_PIN, INPUT);
  pinMode(RELAY_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  setLockRelay(false); // Încuietoarea pornește blocată

  Serial.println("{\"status\":\"rfid_ready\"}");
}

void loop() {
  unsigned long now = millis();

  // Actualizare sunet buzzer și cronometru de 30s al încuietorii
  updateBuzzer();
  handleDoorTimer(now);

  // 1. Verificare comenzi primite de la Raspberry Pi
  if (Serial.available() > 0) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd == "LOCK" || cmd == "RELAY_OFF") {
      lockDoorWithSound();
    } else if (cmd == "UNLOCK_30S" || cmd == "RELAY_ON") {
      unlockDoor30s(millis());
    }
  }

  // 2. Citire card RFID (Control Acces Încuietoare)
  handleRfid();

  // 3. Citire senzori fizici și trimitere JSON periodic
  now = millis();
  if (now - lastTelemetryTime >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryTime = now;

    float temp = dht.readTemperature();
    float hum = dht.readHumidity();
    if (isnan(temp)) temp = 22.5; // Fallback demo
    if (isnan(hum)) hum = 45.0;

    int gas = analogRead(GAS_PIN);
    int pir = digitalRead(PIR_PIN);

    // Protecție automată locală la gaz critic (Fail-Safe)
    if (gas > 450 && !doorUnlocked) {
      setLockRelay(true);
    }

    // 4. Calcul Checksum simplu (Securitate Cibernetică - Integritate Date)
    int checksum = ((int)temp + (int)hum + gas + pir) ^ 0x5A;

    // 5. Trimitere JSON semnat către Raspberry Pi
    Serial.print("{\"temp\":"); Serial.print(temp, 1);
    Serial.print(",\"hum\":"); Serial.print(hum, 1);
    Serial.print(",\"gas\":"); Serial.print(gas);
    Serial.print(",\"pir\":"); Serial.print(pir);
    Serial.print(",\"rfid\":\""); Serial.print(activeRfid);
    Serial.print("\",\"auth\":\""); Serial.print(authStatus);
    Serial.print("\",\"sig\":"); Serial.print(checksum);
    Serial.println("}");
  }
}