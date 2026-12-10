# TradingView → IBKR Webhook

Bot für die "Fibonacci TF Entry 0.975"-Strategie: nimmt Entry- und
Exit-Leiter-Alerts vom TradingView-Indikator entgegen und verwaltet die
komplette Position bei Interactive Brokers automatisch — Einstieg,
Breakeven-Stop, gestaffelte Teilverkäufe und nachgezogener Stop.

## Wie Pine Script und Bot zusammenspielen

**Pine Script kennt eure echte Stückzahl nicht** — nur IBKR weiß, wie viele
Aktien tatsächlich gefüllt wurden. Deshalb ist die Arbeit klar aufgeteilt:

- **[pine/fib_tf_entry_bot.pine](pine/fib_tf_entry_bot.pine)** berechnet
  die Fibonacci-Preise (das kann nur Pine) und feuert bei jeder relevanten
  Level-Berührung einen JSON-Webhook-Alert: welches Level, welcher
  Ziel-Stop-Preis.
- **Der Python-Bot** hält den State (offene Position pro Symbol,
  verbleibende Stückzahl), fragt die tatsächliche Stückzahl live bei IBKR
  ab und entscheidet, was konkret zu tun ist.

### Events, die das Skript feuert

| Event | Wann | Bot-Aktion |
|---|---|---|
| `entry` | 0.975-Level bestätigt (bestehende Logik) | Handelszeiten/Spread/Cash prüfen, Stückzahl berechnen, Market-Buy + Stop-Order platzieren |
| `stop_to_breakeven` | 0.843 berührt | Stop auf den **tatsächlichen** IBKR-Einstandspreis verschieben (nicht den theoretischen Pine-Wert) |
| `level` | 0.786 / 0.707 / 0.618 / 0.5 / 0.382 / 0.236 / 0 berührt | 50% der aktuellen Restposition verkaufen (Market), Stop auf den mitgelieferten Preis (= 2 Level zurück) verschieben |
| `exit_all` | -0.236 berührt | komplette Restposition verkaufen, Stop-Order canceln |

Die Stop-Nachführung "immer 2 Level hinter dem zuletzt berührten Level"
ist im Skript fest verdrahtet: 786→Stop 0.9, 707→Stop 0.843, 618→Stop
0.786, 0.5→Stop 0.707, 0.382→Stop 0.618, 0.236→Stop 0.5, 0→Stop 0.382.

Jedes Event trägt eine `trade_id` (die Bar-Position des Fib-Ankers) — der
Bot ignoriert Level-Events, deren `trade_id` nicht zur aktuell offenen
Position passt (Schutz gegen veraltete/verwechselte Signale).

### Glattstellung vor Handelsschluss

Unabhängig von Pine-Alerts prüft der Bot per Timer, ob `FLATTEN_BEFORE_CLOSE_MINUTES`
(Default 10) vor dem Börsenschluss (16:00 ET, also 15:50 ET) erreicht ist.
Sobald das der Fall ist, werden **alle** bot-verwalteten offenen Positionen einmalig verkauft
und ihre Stop-Orders storniert — unabhängig davon, welches Fib-Level
zuletzt berührt wurde. Das verhindert, dass eine Position über Nacht mit
offenem Stop stehen bleibt und am nächsten Handelstag in eine Kurslücke
läuft.

Ausnahme: Doji-Trades, die schon auf dem Trail laufen (10 R erreicht),
bleiben offen, solange `DOJI_KEEP_TRAILING_OVERNIGHT=true` ist (siehe unten).

### Doji-Trades (Event `doji`)

Das Longterm-Skript („Fibonacci Longterm Achtung/HOLD") schickt bei einem
grünen, gelben oder orangen Doji **ein** JSON-Event; alles Weitere macht der
Bot selbst, es kommen keine Folge-Alerts.

```json
{"secret": "…", "event": "doji", "symbol": "NVDA", "trade_id": "1762790100000",
 "entry": 167.79, "stop": 167.61, "tier": "green"}
```

| Schritt | Was der Bot tut |
|---|---|
| Einstieg | Gleiche Prüfungen wie beim TF-Entry (Spread, Echtzeitdaten, Cash). Stückzahl = Risiko der Farbe / (entry − stop): grün `DOJI_RISK_GREEN_USD` (100), gelb 50, orange 25 — unabhängig von `SIZING_MODE`. Market-Buy, dann Stop-Order und drei Limit-Verkäufe. |
| R | Tatsächlicher Kaufkurs − Stop |
| 2 R / 5 R / 10 R | Grün und Gelb: je ¼ der Position per Limit-Order. Orange genauso (`DOJI_ORANGE_FIRST_TARGET_SHARE`, Vorgabe 0.25 = Viertel; 0.75 = ¾ bei 2 R) (liegen von Anfang an bei IBKR, auch außerhalb der Handelszeit gültig). Rest bei kleinen Stückzahlen: 13 → 3, 3, 3, 4 |
| Stopps | Jedes Viertel mit Ziel hat einen eigenen Stopp; Stopp und Ziel bilden ein OCA-Paar (Typ 2). Füllt das Ziel, streicht oder verkleinert IBKR selbst den Stopp dieses Viertels — und umgekehrt. Die Stopps decken so nie mehr Aktien ab, als noch gehalten werden. Das letzte Viertel hat einen eigenen Stopp, der den Trail macht. Der Bot verschiebt nur die Preise, nie die Stückzahl. |
| Risiko nach Häufung | Seit 05.12. aus: jedes Signal mit dem einfachen Risiko seiner Farbe. Einschaltbar mit `DOJI_BREADTH_HIGH_MULT` / `DOJI_BREADTH_LOW_MULT` (z. B. 2.0 / 0.5: doppeltes Risiko, wenn in den 10 Minuten davor mindestens 6 Dojis anderer Aktien kamen, sonst halbes). Die Verdopplung kostete am 20.11., 25.11. und 04.12. viel. |
| Kauf | Limit knapp über dem Briefkurs (+10 % von R), nie über Signalpreis + 50 % von R; Stückzahl nach diesem Limit, höchstens `DOJI_MAX_POSITION_EUR` je Position. ETFs als CFD. Kein Kauf, wenn der Geldkurs schon am oder unter dem Stopp liegt (`bid_at_stop`, abschaltbar mit `DOJI_REJECT_BID_AT_STOP=false`). |
| Stopp-Treppe | 1,5 R erreicht → Stopp auf Einstieg; 5 R → Stopp auf 2 R; 10 R → Stopp auf 5 R |
| Trail | ab 10 R läuft der Stopp `DOJI_TRAIL_R_…` × R unter dem Höchstkurs mit (grün/gelb 5 R, orange 3 R) |
| Handelsschluss | Positionen ohne Trail werden wie alle anderen 10 Min vor Schluss verkauft. Positionen mit Trail bleiben offen. |
| Außerhalb der Handelszeit | IBKR führt dort keine Stop-Orders aus. Der Bot prüft den Bid alle `DOJI_MONITOR_INTERVAL_SECONDS` selbst (Vorbörse 04:00–09:30 ET, Nachbörse 16:00–20:00 ET) und verkauft bei Unterschreiten des Stopps per Limit `DOJI_EXTENDED_EXIT_BELOW_BID_PCT` (0,5 %) unter dem Bid. In der Nachtsitzung (20:00–04:00 ET) wird nicht gehandelt. |

Doji- und TF-Trades auf demselben Symbol schließen sich gegenseitig aus:
solange einer offen ist, wird der andere ignoriert. Doji-Einstiege sind von
der Eröffnung bis `DOJI_STOP_MINUTES_BEFORE_CLOSE` (15) Minuten vor Schluss
erlaubt — die 30-Minuten-Sperre nach der Eröffnung gilt für Dojis nicht.

**Kaufkraft:** Doji-Einstiege prüfen wie TF-Einstiege das Bargeld. Mit
`DOJI_USE_MARGIN=true` prüfen sie stattdessen `AvailableFunds` (Kaufkraft inkl.
Margin), dann können mehrere Dojis gleichzeitig gekauft werden.

**Trade-Journal:** Jeder Doji-Alarm landet in `/data/doji_signals.csv`
(gekauft, abgelehnt mit Grund, ignoriert), jeder geschlossene Doji-Trade in
`/data/doji_trades.csv` mit den echten Ausführungen: Kaufkurs, R, Höchst- und
Tiefstkurs (max/min R), Ausstiegsgrund, Durchschnitts-Verkaufskurs, Gewinn in
USD und in R, Kommission. Ab Pine v36 steht in `doji_signals.csv` auch die
Doji-Kerze selbst, zum Auswerten, welche Formen am besten laufen (kein Filter):
Kerzengröße in % des Kurses und in 1m-ATR, Körper und beide Dochte in % der
Kerze, unterer Docht als Vielfaches des Körpers, Volumen, beide 1m-Supertrends
(10/1, 10/3), Hoch unter EMA 8 (1m und 15m) und Erstberührung des Levels
(`first_touch`). Mit gesetztem `JOURNAL_TOKEN`:

- `https://DOMAIN/doji/stats?token=…` — Gewinnquote, Gewinn und R je Farbe,
  Ergebnisse der Alarme, offene Doji-Trades
- `https://DOMAIN/doji/trades.csv?token=…` und `…/doji/signals.csv?token=…` —
  die Rohdaten zum Herunterladen

- `https://DOMAIN/doji/tv.txt?token=…` — dieselben Trades als kurzer Text für
  den TradingView-Indikator „Doji Bot Trades“ (lokales Pine-Skript): in dessen
  Einstellungen einfügen, dann stehen Kauf, Stopp, Ausstieg und Ergebnis jedes
  Bot-Trades im Chart des Symbols.

Ohne gesetztes `JOURNAL_TOKEN` gilt ein Token, das der Bot aus `WEBHOOK_SECRET`
ableitet (24 Zeichen, das Secret lässt sich daraus nicht zurückrechnen). Er
gilt für die Doji- und die TF-Seiten.

**Leiter-Alarme vor dem Einstieg:** TradingView liefert den 0.843-Alarm
(„Stop auf Einstieg“) oft ein paar Sekunden vor dem Einstiegs-Alarm. Leiter-Alarme
ohne passenden offenen Trade kann sich der Bot `TF_LADDER_BUFFER_SECONDS` lang
merken und nach dem Kauf anwenden. **Seit 10.12. aus (0):** diese Alarme stammen
von der Signalkerze selbst (Hoch über den Leiter-Levels, also VOR dem Kauf
erreicht); beim VZ-Trade verkaufte der Bot deshalb sofort nach dem Kauf. Zusätzlich
ignoriert der Bot jeden Leiter-Alarm, dessen neuer Stop nicht unter dem aktuellen
Bid liegt (`stop_above_market`). Wenn eingeschaltet, gilt: Vorher
wartet er, bis IBKR die neue bzw. nach einem Teilverkauf die verkleinerte Position
zeigt (`TF_LADDER_POSITION_WAIT_SECONDS`, 10), damit nichts doppelt verkauft wird;
zeigt IBKR sie nicht, lässt er den Rest lieber aus. Nachgeholte Alarme stehen in
`tf_signals.csv` mit `nachgeholt=ja`.

**TF-Trade-Protokoll:** Dasselbe für die TF-Trades. `/data/tf_signals.csv`:
jeder Einstiegs-Alarm (gekauft, oder nicht gekauft mit Grund und Spread) und
die Leiter-Alarme offener Trades. `/data/tf_trades.csv`: jeder geschlossene
TF-Trade mit Fib-Level des Einstiegs (0.9 / 0.95 / 0.975, aus dem `info`-Feld
des Pine-Alarms), echtem Kaufkurs, Abweichung zum Signal, höchstem und
tiefstem Kurs während des Trades (1-Minuten-Kerzen von IBKR), erreichten
Leiter-Stufen, Ausstiegsgrund (Leiter, `exit_all`, Glattstellung vor Schluss,
Stop), Gewinn netto, R und Ergebnis. Ein Stop, der bei IBKR auslöst, wird vom
Monitor daran erkannt, dass die Position weg ist.

- `https://DOMAIN/tf/report?token=…` — lesbare Seite: Gesamtbild je Level,
  offene Trades, geschlossene Trades, Gründe für nicht gekaufte Signale
- `https://DOMAIN/tf/stats?token=…` — dieselben Zahlen als JSON
- `https://DOMAIN/tf/trades.csv?token=…` und `…/tf/signals.csv?token=…` — Rohdaten

**Daten bleiben erhalten:** Der Ordner `/data` (Protokolle und offene Positionen)
liegt auf dem Server unter `/opt/ibkr_webhook_data` (siehe `docker-compose.yml`)
und nicht mehr in einem Docker-Volume. Ein Volume gehört zum Projekt und wird
beim Löschen in Hostinger mitgelöscht, der Ordner nicht. Zusätzlich sollten vor
jedem Löschen die CSV-Dateien heruntergeladen werden.

**Stände des Bots:** Beim Start berechnet der Bot einen kurzen Code (Stand) aus
seinen Programmdateien und allen Einstellungen außer den Geheimnissen. Jede Zeile
in `doji_signals.csv`, `doji_trades.csv`, `tf_signals.csv` und `tf_trades.csv`
trägt den Stand, unter dem sie entstanden ist (Trades den Stand beim Kauf).
`/data/versions.csv` (`https://DOMAIN/versions.csv?token=…`) listet jeden Stand
mit Startzeit, „Programm geändert“ und den geänderten Einstellungen. `/health`
zeigt den aktuellen Stand, `/tf/report` die Ergebnisse je Stand, `/tf/stats` und
`/doji/stats` enthalten `by_stand`. So lässt sich vergleichen, ob es nach einer
Änderung besser oder schlechter lief. `/data/other_alerts.csv` hält die Texte
fest, die der Bot ignoriert (Achtung, HOLD, K=0).

**TF-Wochenauswertung:** `tools/weekly_tf_review.py` wertet eine Woche TF-Signale
aus: was der Bot gekauft hat, was nicht und warum, wie die nicht gekauften
Signale weitergelaufen wären (Nachspielen mit 5-Minuten-Kursen von Yahoo und den
Leiter-Alarmen aus `/data/tf_ladder.csv`), und ob andere Handelszeiten
(z. B. 09:30–15:50 New Yorker Zeit) oder eine andere Spread-Grenze mehr
Rendite gebracht hätten. Aufruf: `python3 tools/weekly_tf_review.py --token TOKEN`
(`--days 7`, `--out datei.md`; mit `--dir ordner` aus heruntergeladenen CSVs).
Der Bot schreibt dafür jeden Leiter-Alarm mit, auch ohne Kauf
(`https://DOMAIN/tf/ladder.csv?token=…`). Kommissionen und Slippage sind im
Nachspielen nicht enthalten, die Ergebnisse sind ein Vergleich der Regeln.

**Rote Kerze (`tier: "red"`):** Zusatz-Signal des TF-Skripts, dicke rote Kerze
(Körper 60–80 % der Kerze) bei K = 0, beide Supertrends rot, EMAs in Reihenfolge,
Hoch unter EMA 8, Kerzentief auf oder unter einem der Fib-Level 0.618 / 0.8409 /
0.9 / 0.95 / 0.975 / 0.995. Kommt als `event: "doji"` mit `tier: "red"` und läuft
auf dem Doji-Weg: Kauflimit knapp über dem Ask, Viertel bei 2 / 5 / 10 R, Stopp-
Leiter, Trail. Eigenes Risiko `DOJI_RISK_RED_USD` (50 $) ohne Breadth-Faktor,
eigener Trail `DOJI_TRAIL_R_RED` (5 R). Sie zählt nicht für die Doji-Breadth und
steht in eigenen Dateien: `/data/red_signals.csv`, `/data/red_trades.csv`
(`https://DOMAIN/red/stats?token=…`, `/red/trades.csv`, `/red/signals.csv`), nicht in
den Doji-Zahlen.

**Handy-Warnung (Telegram):** Ein Wächter prüft jede Minute die Verbindung zu
IBKR, verbindet selbst neu und schickt eine Telegram-Nachricht, wenn sie werktags
zwischen 09:00 und 16:00 New Yorker Zeit länger als `ALERT_DISCONNECT_MINUTES`
(5) weg ist, danach stündlich. Läuft alles, kommt nichts (Entwarnung nur mit
`ALERT_ALL_CLEAR=true`). Einschalten: bei @BotFather einen
Telegram-Bot anlegen, ihm eine Nachricht schicken, `TELEGRAM_BOT_TOKEN` setzen
(`TELEGRAM_CHAT_ID` darf leer bleiben, der Bot nimmt den Chat, der ihm zuletzt
geschrieben hat, und merkt ihn sich in `/data/telegram_chat.txt`). Test:
`https://DOMAIN/notify/test?token=…`.

Der Listenalarm des Longterm-Skripts schickt auch seine Achtung/HOLD/K=0-
Texte an den Webhook. Der Bot kauft daraus nichts, verteilt sie aber
(`alert_mail.py`), weil TradingView nur zwei Listenalarme erlaubt und der
Alarm darum ohne Handy-Benachrichtigung läuft:

- Texte mit `[Handy]` am Ende (die Auswahl des Skripts: EMA, HOLD, grüner Doji,
  Achtung bei größeren Werten) gehen sofort per Telegram aufs Handy.
- EMA, HOLD und grüner Doji kommen zusätzlich sofort per Mail
  (`MAIL_IMMEDIATE`), nach einem grünen Doji auch, ob der Bot gekauft hat.
- K=0 und TP (`MAIL_DIGEST`) werden `ALERT_DIGEST_SECONDS` (30) gesammelt und
  als **eine** Mail geschickt, ETFs zuerst, dann nach Marktkapitalisierung und
  Umsatz (aus dem Anhang `| Typ … MK … DV …` jeder Meldung), dazu ein kurzer
  Telegram-Hinweis. Später eintreffende starten eine neue Mail, nichts geht
  verloren.

Mail einschalten: in GMX den POP3/IMAP-Zugriff erlauben, dann `MAIL_USER`
(GMX-Adresse) und `MAIL_PASSWORD` setzen; `MAIL_TO` ist sonst dieselbe Adresse,
Server `mail.gmx.net:587`. Mit einer Gmail-Adresse nimmt der Bot automatisch
`smtp.gmail.com`; als Passwort dann ein Google-**App-Passwort** (Google-Konto →
Sicherheit → Bestätigung in zwei Schritten an → App-Passwörter), Leerzeichen darin
sind egal. `MAIL_TO` kann trotzdem die GMX-Adresse sein. Test: `https://DOMAIN/notify/test_mail?token=…`.
Mail-Adresse und Passwort stehen nicht in `versions.csv`.

## Architektur (2 Docker-Container + externer Traefik-Reverse-Proxy)

- **ib-gateway** — headless IB Gateway, Login/2FA-Automatisierung via IBC
  (Image `ghcr.io/gnzsnz/ib-gateway`). Nur im internen Docker-Netz erreichbar.
- **webhook** — FastAPI-Service (`app/`), verwaltet Positionen und Orders.
  Persistiert offene Trades in `/data/positions.json` (Docker-Volume),
  überlebt also einen Container-Neustart. Wird per Traefik-Labels von einem
  separat laufenden Traefik-Reverse-Proxy erkannt (kein eigener Reverse
  Proxy mehr in diesem Stack).
- **Reverse Proxy / HTTPS:** übernimmt ein separat deployter Traefik-Stack
  (z. B. Hostinger Docker-Manager → "Traefik bereitstellen"), der per
  Docker-Socket automatisch Container mit `traefik.enable=true`-Label
  erkennt und Let's-Encrypt-Zertifikate zieht. Läuft er mit
  `network_mode: host`, braucht er kein gemeinsames Docker-Netzwerk mit
  diesem Stack — die Labels auf dem `webhook`-Service in
  [docker-compose.yml](docker-compose.yml) reichen aus. Der
  Certificate-Resolver-Name in den Labels (`letsencrypt`) muss zum Namen
  passen, den der Traefik-Stack in seinem `--certificatesresolvers.<name>...`
  Command-Flag verwendet.

## Voraussetzungen

- Hostinger VPS (Ubuntu 22.04/24.04), Docker + Docker Compose Plugin
- Eine Domain/Subdomain, deren A-Record auf die VPS-IP zeigt
- Ein separat laufender Traefik-Reverse-Proxy auf demselben VPS (z. B. über
  Hostinger Docker-Manager → "Traefik bereitstellen"), der Port 80/443
  belegt und HTTPS für diesen Stack übernimmt — siehe Architektur oben
- IBKR Paper-Trading-Zugang (separate Login-Daten vom Live-Konto)
- **Echtzeit-Marktdaten-Abo** für die gehandelten Symbole (Aktien und
  Futures) bei IBKR — der Spread-Check und die EUR/USD-Kursabfrage brauchen
  Live-Kurse. Ohne Abo, oder wenn IBKR für ein Symbol nur Delayed-Daten
  liefert, wird der Entry abgelehnt — das ist ein bewusst *sicherer*
  Fehlerzustand: keine Echtzeitdaten → keine Order, statt eine Order auf
  Basis veralteter Kurse abzusetzen

Docker installieren, falls noch nicht vorhanden:

```bash
curl -fsSL https://get.docker.com | sh
```

## Setup

```bash
cp .env.example .env
```

`.env` bearbeiten:

- `DOMAIN` — deine Subdomain
- `WEBHOOK_SECRET` — mit `openssl rand -hex 32` generieren
- `IB_USERID` / `IB_PASSWORD` — deine IBKR **Paper**-Zugangsdaten
- `SIZING_MODE=fixed_shares`, `FIXED_SHARES_QTY=1` für den ersten Test
  (später auf `fixed_risk` umstellen, siehe unten)
- `DRY_RUN=true` für den ersten Test lassen

Stack starten:

```bash
docker compose up -d --build
```

IB-Gateway-Login prüfen (kann beim ersten Mal etwas dauern):

```bash
docker compose logs -f ib-gateway
```

Webhook-Status:

```bash
curl https://DEINE_DOMAIN/health
```

Sollte `{"status":"ok","ib_connected":true}` liefern.

## Pine Script in TradingView einrichten

1. [pine/fib_tf_entry_bot.pine](pine/fib_tf_entry_bot.pine) in den
   TradingView Pine-Editor kopieren, als Indikator zum Chart hinzufügen.
2. In den Indikator-Einstellungen unter **Webhook** das Feld
   `Webhook Secret` auf denselben Wert wie `WEBHOOK_SECRET` in `.env` setzen.
3. Einen einzigen Alert auf dieses Skript anlegen:
   - **Condition:** das Indikator-Skript auswählen
   - **Trigger:** "Any alert() function call"
   - **Webhook URL:** `https://DEINE_DOMAIN/webhook`
   - Nachricht/Message-Feld kann leer bleiben — der Text kommt dynamisch
     aus den `alert()`-Aufrufen im Skript.

Alle vier Event-Typen (entry, stop_to_breakeven, level, exit_all) laufen
über diesen einen Alert.

## Testen

Mit `DRY_RUN=true` kannst du einen Entry manuell simulieren, ohne dass
etwas bei IBKR ausgelöst wird:

```bash
curl -X POST https://DEINE_DOMAIN/webhook \
  -H "Content-Type: application/json" \
  -d '{
    "secret": "DEIN_WEBHOOK_SECRET",
    "event": "entry",
    "symbol": "AAPL",
    "trade_id": "12345",
    "entry": 220.00,
    "stop": 215.00
  }'
```

Antwort zeigt die berechnete Stückzahl, den geprüften Spread und den
FX-Kurs, ohne eine echte Order zu senden. Wenn das passt: `DRY_RUN=false`
setzen, `docker compose up -d` erneut ausführen, und im TradingView-Chart
live mitverfolgen bzw. mit `docker compose logs -f webhook` prüfen, wie
Entry, Breakeven-Stop und Teilverkäufe nacheinander reinkommen.

## Von "1 Aktie" auf risikobasierte Größe umstellen

Phase 1 (`SIZING_MODE=fixed_shares`, `FIXED_SHARES_QTY=1`) prüft nur, ob
die komplette Kette (Entry → Breakeven → Teilverkäufe → Exit) sauber
durchläuft. Sobald das zuverlässig funktioniert:

```
SIZING_MODE=fixed_risk
FIXED_RISK_USD=100
MAX_POSITION_EUR=50000
```

Dann: Stückzahl = `FIXED_RISK_USD ÷ |Entry − Stop|`. Beispiel: Entry 250,00 $,
Stop 249,50 $ → 0,50 $ Risiko je Aktie → 200 Stück, macht 100 $ Risiko.
Das Risiko ist bewusst in USD angegeben, weil Entry und Stop von
TradingView in USD kommen — eine Umrechnung würde den Betrag nur mit dem
Tageskurs verwackeln.

Gedeckelt wird das Ganze durch `MAX_POSITION_EUR`. Greift der Deckel,
fällt das Risiko unter den eingestellten Wert; der Bot protokolliert das
dann mit `Position cap bound`, damit die kleinere Stückzahl nicht wie ein
Rechenfehler aussieht. Bei engen Stops ist das schnell der Fall: 0,10 $
Abstand ergäbe rechnerisch 1.000 Stück à 119 $ — also weit über 50.000 €.

## Live schalten

Erst wenn Paper-Trading zuverlässig läuft:

1. In `.env`: `IB_USERID`/`IB_PASSWORD` auf die **Live**-Zugangsdaten setzen
2. `TRADING_MODE=live`, `IB_PORT=4003`
3. `docker compose up -d`

## Bot-Regeln — Umsetzung & bewusste Annahmen

- **Handelszeiten:** Das Fenster richtet sich nach der US-Börsenzeit
  (`TRADING_TIMEZONE=America/New_York`, Sommer-/Winterzeit werden
  automatisch berücksichtigt). Die Börse läuft 09:30–16:00 ET; neue Entries
  gibt es erst `TRADING_SKIP_MINUTES_AFTER_OPEN` (Default 30) Minuten nach
  der Öffnung und nur bis `TRADING_STOP_MINUTES_BEFORE_CLOSE` (Default 60)
  Minuten vor dem Schluss, also 10:00–15:00 ET (in Deutschland 16–21 Uhr,
  in den Wochen mit abweichender Zeitumstellung 15–20 Uhr). Das Zeitfenster
  gilt **nur für neue Entries**; eine bereits offene Position wird auch
  außerhalb davon weiter verwaltet (Stop/Teilverkäufe) und erst kurz vor
  dem Börsenschluss komplett glattgestellt, damit nichts über Nacht offen
  bleibt.
- **Spread-Filter:** Passt die erste Quote nach dem Entry-Alert, kauft der
  Bot **sofort** — es wird nichts abgewartet. Nur wenn sie nicht passt,
  beobachtet er die Quote bis zu `QUOTE_MAX_WAIT_SECONDS` (Default 2 s)
  weiter, ob sie sich beruhigt, und kauft, sobald sie alle Regeln besteht.
  Gewartet wird also nur bei Entries, die sonst abgelehnt würden. Ab dem
  zweiten Sample wird der **schlechtere** Wert aus dem Median und der
  letzten Quote bewertet: ein Spread, der jetzt breit ist (oder über die
  Wartezeit überwiegend breit war), lehnt immer ab, Mitteln kann den
  Einstieg also nie günstiger rechnen als ein einzelner Blick. Die
  Kehrseite des Sofort-Kaufs: Eine einzelne, zufällig enge erste Quote
  reicht zum Einstieg. Es gelten drei Regeln, alle müssen bestehen:
  - `spread_too_wide`: `(Ask-Bid)/Mid` über `MAX_SPREAD_PCT` (in Prozent).
    Der Default `0.05` (= 0,05 %) ist für Live-Betrieb gedacht; beim
    Paper-Testen mit verzögerten Kursen ist er zu scharf. Dafür
    `MAX_SPREAD_PCT=0.5` in die `.env` setzen und vor dem Live-Betrieb
    wieder zurückdrehen.
  - `spread_too_wide_for_risk`: der Spread darf höchstens
    `MAX_SPREAD_PCT_OF_RISK` (Default 25) Prozent des Risikos pro Aktie
    betragen. Risiko = `min(Entry, aktueller Ask) − Stop`: fällt der Kurs
    Richtung Stop, wird der Spread relativ größer, nie kleiner. Beispiel:
    Entry 200,00, Stop 199,74 → Risiko 0,26 → maximal 0,065 Spread. Ein
    Spread von 10–20 Cent wird damit abgelehnt, auch wenn er in Prozent
    vom Kurs klein wirkt. `0` schaltet die Regel ab.
  - `price_ran_away`: liegt der letzte Ask um mehr als
    `MAX_ENTRY_SLIPPAGE_PCT_OF_RISK` (Default 25) Prozent des Risikos über
    dem Entry-Preis aus TradingView, wird nicht mehr gekauft — das Setup,
    das ausgelöst hat, ist dann nicht mehr das, was man kaufen würde.
    `0` schaltet die Regel ab.

  Außerdem lehnt der Bot ab, wenn der Stop nicht unter dem Entry liegt
  (`stop_not_below_entry`) oder der Kurs schon am/unter dem Stop steht
  (`price_at_or_below_stop`). Positionswert und Cash-Check rechnen mit dem
  letzten Ask des Fensters, also dort, wo ein Market-Buy tatsächlich
  füllen würde. Jeder Entry loggt Bid, Ask, Spread in USD und Prozent,
  Median/letzten/größten Spread und das Verhältnis zum Risiko
  (`Quote check <SYMBOL>: …`), auch bei Ablehnung.
  Der EUR/USD-Kurs für Cash-Check und Positionsgrenze wird im Hintergrund
  alle 5 Minuten aufgefrischt und beim Entry aus dem Zwischenspeicher
  gelesen (nur bei einem Ausfall des Refreshs wird live nachgefragt), damit
  der Entry nicht darauf warten muss. TradingView bricht Webhooks nach
  3 Sekunden ab; die Order wird trotzdem verarbeitet, im Alert-Log steht
  dann aber ein Fehler.
- **Cash-Limit:** vor jedem Entry wird `TotalCashValue` (Basiswährung EUR)
  live bei IBKR abgefragt; reicht das nicht für die neue Position, wird
  sie abgelehnt. Mehrere Symbole können parallel offen sein, solange
  jeweils genug Cash da ist — es gibt keine Margin-Nutzung. Die Abfrage
  läuft über `reqAccountSummary`, das alle Werte bereits in Kontowährung
  liefert und als Währung deren echtes Kürzel (z. B. `EUR`) meldet — nicht
  das Pseudo-Kürzel `BASE`, das es nur bei `reqAccountUpdates` gibt.
  Passt keine Zeile zu `ACCOUNT_CURRENCY`, wird der Entry abgelehnt statt
  einen Fremdwährungsbetrag als Kontowährung zu verrechnen.
- **Teilverkäufe als Market-Order:** wie besprochen — da der Spread schon
  beim Entry geprüft wird, ist eine Limit-Order mit Ausführungsrisiko
  hier nicht nötig.
- **Kleine Stückzahlen:** bei `FIXED_SHARES_QTY=1` (oder sehr kleiner
  risikobasierter Größe) läuft die Halbierungs-Leiter schnell auf 0 —
  sobald die Restposition ≤1 Stück ist, verkauft ein Level-Event den
  kompletten Rest statt nochmal zu halbieren.
- **EUR/USD:** live über eine Forex-Kursabfrage bei IBKR (`EURUSD`), nicht
  über IBKR's internen `ExchangeRate`-Account-Tag, um Verwechslung der
  Umrechnungsrichtung auszuschließen.
- **Partial Fills (Teilausführungen):** Nach dem Market-Buy wartet der Bot
  auf die tatsächliche Ausführung (`IBKRClient.wait_for_fill`) und liest die
  wirklich gefüllte Stückzahl aus dem Order-Status aus. Bekommt er z. B. nur
  900 statt der berechneten 1000 Aktien, wird die Stop-Order für genau diese
  900 Stück gesetzt und auch der gespeicherte Position-State (`quantity`)
  auf 900 korrigiert — nicht auf die ursprünglich angeforderte Menge. Das
  Gesamtrisiko in EUR sinkt dadurch automatisch proportional (Risiko pro
  Aktie bleibt gleich, nur weniger Aktien). Die Gewinnmitnahme-Leiter
  (`level`-Events) fragt ohnehin bei jedem Schritt die live-Position bei
  IBKR ab statt den gespeicherten State zu benutzen, rechnet also immer
  automatisch auf die tatsächlich vorhandene Stückzahl um.
- **Nur Echtzeitdaten bei IBKR:** Vor jedem Entry prüft der Bot den
  `marketDataType` des IBKR-Tickers (1 = Live). Liefert IBKR für ein Symbol
  nur Delayed- oder Frozen-Daten (kein Echtzeit-Abo für dieses Symbol/diese
  Aktien-/Futures-Kontraktklasse abgeschlossen), wird der Entry mit
  `"reason": "delayed_market_data"` abgelehnt statt auf veralteten Kursen zu
  handeln. Betrifft sowohl Aktien als auch Futures. Meldet IBKR überhaupt
  keinen Typ, wird das protokolliert — `ib_async` belegt das Feld nämlich
  mit 1 vor, „live" wäre hier also eine unbelegte Annahme.
- **`ALLOW_DELAYED_MARKET_DATA` (nur fürs Paper-Trading):** Echtzeit-Abos
  werden zwischen Live- und Paper-Login geteilt, aber IBKR vergibt das
  Recht immer nur an **eine** aktive Sitzung. Bist du selbst eingeloggt,
  steht das Gateway ohne Kurse da und jeder Entry scheitert an
  `no_market_data`. Mit `ALLOW_DELAYED_MARKET_DATA=true` fordert der Bot
  stattdessen verzögerte Kurse an (`reqMarketDataType(3)`; wo die
  Berechtigung greift, liefert IBKR weiterhin Live-Daten) und handelt auf
  bis zu 15 Minuten alten Preisen. Das ist eine Testkrücke, um die Kette
  Entry → Breakeven → Teilverkäufe durchzuspielen — **vor dem Live-Betrieb
  zwingend wieder auf `false`**.
- **Zeitverzug bei TradingView:** Der Bot bekommt aus dem Webhook-Payload
  keine Information darüber, ob TradingView das Chart mit 15-Minuten-Verzug
  anzeigt (das ist ein reines TradingView-Datenabo-Thema, das im Pine-Skript
  technisch nicht auslesbar ist). Der obige Echtzeit-Check auf IBKR-Seite
  fängt zuverlässig ab, dass der Bot selbst nie auf Basis veralteter Kurse
  eine Order platziert — für TradingView-seitig verzögerte Symbole muss die
  Watchlist/der Alert manuell auf Symbole mit TradingView-Echtzeit-Abo
  beschränkt werden.

## Dateien

- `pine/fib_tf_entry_bot.pine` — dein Original-Indikator + Webhook-Alerts
  für Entry und die komplette Exit-Leiter
- `app/main.py` — Webhook-Endpunkt, Auth, Event-Routing
- `app/handlers.py` — Logik pro Event (entry/breakeven/level/exit_all)
- `app/sizing.py` — Stückzahl-Berechnung (fixed_shares / fixed_risk)
- `app/spread.py` — Bewertung der gesammelten Bid/Ask-Quotes (Spread, Risiko-Verhältnis, Preisdrift)
- `app/state.py` — persistenter Positions-State pro Symbol
- `app/trading_hours.py` — Handelsfenster in US-Börsenzeit
- `app/ibkr_client.py` — IBKR-Verbindung, Kurse, Orders (ib_async)
- `app/models.py` — erwartetes Alert-JSON-Format
- `app/config.py` — alle Einstellungen (aus `.env`)
