# Checklist verificare `ApexBridge.mq5` (v2.16) — cont MT5 DEMO, manual, în MetaEditor/MetaTrader

Acest document e pentru tine (owner), nu pentru automatizare. Nimic din el nu poate
fi rulat de Claude — nu există toolchain MQL5 în mediul cloud, și scopul explicit
al verificării e să confirmi manual, pe un cont DEMO real, ce review-ul static și
testele Python nu pot dovedi.

**Reguli obligatorii cât timp faci asta:**
- Cont **MT5 DEMO**, niciodată live. Verifică explicit în MetaTrader (titlul
  ferestrei / Account tab) că e demo înainte de orice pas care trimite o comandă.
- Nu-mi trimite parole, token-uri, chei API sau secretul de bridge — nici în chat,
  nici în vreun fișier pe care mi-l arăți. Dacă ai nevoie să confirmi ceva din
  `.env`/secret, descrie rezultatul ("a mers" / "a dat eroare X"), nu valoarea.
- `A4T_LIVE_EXECUTION` trebuie să rămână **neschimbat** (dezactivat) pe tot
  parcursul — nu e nevoie să-l activezi pentru niciun pas de mai jos.
- Dacă vreun pas îți cere o acțiune pe care nu o înțelegi sau care ți se pare
  riscantă, oprește-te și întreabă înainte de a continua.

Rulează pașii în ordine. La final, raportează-mi rezultatul fiecărei secțiuni
(✅ / ❌ + mesajul exact din Journal/Experts), nu doar un "a mers".

---

## 0. Pregătire

- [ ] Un cont MT5 **demo** deschis, cu fonduri de test, pe un broker care oferă MT5.
- [ ] `mt5/ApexBridge.mq5` (branch `claude/apex4traders-platform-v1`, versiunea
      din antet trebuie să fie **2.16**) copiat în `MQL5/Experts`.
- [ ] URL-ul bot-ului adăugat la **Tools → Options → Expert Advisors → Allow
      WebRequest for listed URL**.
- [ ] Contul tău de platformă are MT5 **conectat** (`POST mt5/connect` din
      pagina/flow-ul de conectare) — secretul de bridge e introdus în câmpul
      `Secret` al EA-ului.
- [ ] **Algo Trading** activat (butonul din toolbar MT5).

---

## 1. Compilare fără erori

- [ ] Deschide `ApexBridge.mq5` în MetaEditor, apasă **F7** (Compile).
- [ ] Tab-ul **Errors** din MetaEditor: 0 erori. Avertismente (warnings) sunt
      acceptabile, dar notează-le dacă apar.
- [ ] Atașează EA-ul pe chart-ul simbolului dorit (ex. EURUSD, M5 — timeframe-ul
      trebuie să corespundă cu `TIMEFRAME` setat pe platformă).
- [ ] Journal-ul MT5 arată linia de start:
      `ApexBridge started → <BotURL> (<SYMBOL> <TIMEFRAME>)`

**Dacă pică aici:** trimite-mi mesajul EXACT de eroare din tab-ul Errors (linie +
cod), nu o reformulare — e singurul lucru care-mi permite să repar fără acces la
MetaEditor.

---

## 2. Sync: MODE / SPEC / TIMEFRAME / LEVERAGE

- [ ] După primul sync (≤ `SyncSeconds`, implicit 10s), pagina de status MT5 din
      platformă (`GET mt5/status`) arată `connected: true` și un `mode` concret
      (`demo`, niciodată gol).
- [ ] `canActivate` devine `true` (confirmă că `MODE=` a fost citit).
- [ ] Activează MT5 ca broker activ (`POST mt5/activate`) — trebuie să răspundă
      200, cu `mode: "demo"`.
- [ ] Dacă ai acces la Experts/Journal tab cu logging verbose, sau poți inspecta
      traficul (ex. un proxy local doar pentru tine, nu-mi trimite conținutul),
      confirmă că body-ul de sync conține linii `SPEC=...` (5 câmpuri) și
      `LEVERAGE=<număr>` — nu e obligatoriu să-mi arăți body-ul brut, e suficient
      să confirmi că activarea a mers și că `leverage_for` nu dă eroare mai jos.

**Ce verifică asta:** fără `MODE=`, platforma refuză să activeze MT5 ca broker
(`MODE_UNVERIFIED`); fără `LEVERAGE=`, dimensionarea automată a poziției e
refuzată explicit, nu ghicită.

---

## 3. OPEN, ACK, reject, expiry

### 3a. OPEN normal → FILLED
- [ ] Pornește automatizarea pe acest cont (demo) cu o regulă simplă, SAU
      folosește un buton manual de trade dacă platforma îl oferă pentru conturi
      MT5.
- [ ] În Journal: `ApexBridge: OPEN BUY/SELL X.XX → filled @ ...`
- [ ] Poziția apare în MT5 (tab **Trade**) cu SL/TP vizibile pe chart, exact ca
      cele trimise.
- [ ] Pe platformă, poziția apare ca deschisă (nu mai "pending") după ce EA-ul a
      confirmat fill-ul.

### 3b. Reject (opțional, dacă poți simula ușor)
- [ ] Dacă poți forța un reject (ex. cerând un lot peste `SYMBOL_VOLUME_MAX`,
      sau cu piața închisă pentru acel instrument), Journal arată
      `ApexBridge: OPEN ... → REJECTED <retcode>`.
- [ ] Platforma NU afișează poziția ca deschisă pentru acel ordin.

### 3c. Expiry
- [ ] Acesta e cel mai greu de provocat manual (fereastra e scurtă, ~90s pe
      server). Dacă vrei să-l testezi explicit, cel mai simplu e: oprești
      Algo Trading pe chart imediat după ce o comandă e emisă de platformă (ca
      EA-ul să NU o execute la următorul sync), aștepți >90s, repornești Algo
      Trading. Ar trebui să vezi în Journal:
      `ApexBridge: OPEN <id> expired before it could run — skipped`
      și pe platformă comanda dispare din coadă fără să fie niciodată trimisă
      la broker.
- [ ] Dacă acest pas e prea greu de reprodus manual, e acceptabil să-l marchezi
      "neverificat manual" — spune-mi explicit, nu raporta ca trecut dacă nu
      l-ai văzut cu ochii tăi în Journal.

---

## 4. CLOSE pe ticket

- [ ] Cu poziția din pasul 3a încă deschisă, cere o închidere din platformă
      (manual sau automatizare care decide să închidă).
- [ ] Journal: `ApexBridge: CLOSE → done`.
- [ ] Poziția dispare din tab-ul **Trade**, apare în **History** cu P&L corect.
- [ ] Pe platformă, poziția devine "closed" abia DUPĂ ce vezi confirmarea de mai
      sus — nu imediat ce ai apăsat butonul de close (asta e exact fix-ul din
      `312580d`: nu mai e "pending" fals confirmat).
- [ ] (Avansat, opțional) Dacă vrei să testezi explicit protecția pe ticket:
      deschide manual o poziție NOUĂ pe același simbol direct din MT5 (nu prin
      platformă) chiar înainte ca o comandă CLOSE veche să ajungă la EA, și
      verifică în Journal că apare `WRONG_POSITION` în loc ca EA-ul să-ți
      închidă poziția nouă. E un test de nișă — nu insista dacă e complicat să-l
      aranjezi.

---

## 5. Restart EA fără replay (dedup persistent)

- [ ] Plasează un ordin (ca la 3a) și, IMEDIAT după ce vezi `filled` în Journal
      dar ÎNAINTE de următorul sync (ai ~10s), scoate EA-ul de pe chart și
      repune-l (sau restart complet MetaTrader).
- [ ] După restart, urmărește Journal-ul câteva cicluri de sync.
- [ ] **Nu trebuie să apară un al doilea ordin** pentru același id — dacă
      serverul retrimite comanda (pentru că ACK-ul inițial nu a ajuns), EA-ul
      trebuie să răspundă cu `ACK=<id>|DUPLICATE|0` fără să mai cheme
      `trade.Buy`/`trade.Sell`.
- [ ] Nu trebuie să apară o a doua poziție deschisă pe cont pentru acel ordin.
- [ ] (Opțional, confirmare tehnică) Dacă vrei să verifici mecanismul direct:
      în MetaEditor → **Toolbox → Global Variables** (sau meniul corespunzător
      din MT5), ar trebui să vezi variabile cu prefixul `ApexBridgeDone_`
      rămânând acolo și după restart.

**Acesta e testul cel mai important din listă** — exact bug-ul pe care l-a
semnalat Codex (dedup doar în memorie, pierdut la restart).

---

## 5b. Un singur terminal pe secret (install binding, nou în 2.14)

- [ ] În Journal, la pornire, EA-ul scrie `install=<un număr>` pe linia de
      start (`ApexBridge started → ... install=12345678901`). Notează acest
      număr — e id-ul acestui terminal, persistent (nu se schimbă la
      restart EA sau MetaTrader).
- [ ] (Opțional, dacă ai un al DOILEA terminal/cont demo la îndemână) Lipește
      ACELAȘI secret de bridge în al doilea terminal și atașează EA-ul.
      Primul terminal care a sincronizat cu acel secret trebuie să continue
      normal; al doilea trebuie să vadă în Journal:
      `ApexBridge: this secret is bound to a DIFFERENT installation. No
      commands will run here...` și să nu mai primească nicio comandă.
- [ ] Confirmă că regenerarea secretului din dashboard (`Generate new
      secret`) eliberează legătura — primul terminal (cu secretul vechi)
      ar trebui să primească `ERR=upgrade_required`-ul NU, ci de fapt
      `ERR=bad secret` (secretul vechi e deja revocat), iar al doilea
      terminal, dacă pui noul secret acolo, devine cel legat.
- [ ] Nu insista pe acest pas dacă nu ai un al doilea terminal disponibil —
      e opțional; binding-ul cu UN singur terminal (pasul 0-5) e suficient
      pentru verificarea de bază.

---

## 6. Confirmare: nicio comandă nu ajunge pe live

- [ ] Verifică explicit, înainte și după toate testele de mai sus, că contul
      folosit în MetaTrader e **demo** (titlul ferestrei MT5, sau Account →
      Properties).
- [ ] Pe platformă, verifică (`GET mt5/status`) că `mode` raportat e mereu
      `"demo"` pe tot parcursul testelor — dacă vezi vreodată `"live"` sau
      `"contest"` fără să te fi conectat intenționat la un cont de alt tip,
      oprește-te și spune-mi.
- [ ] Confirmă (fără să-mi trimiți valoarea) că `A4T_LIVE_EXECUTION` e în
      continuare dezactivat în mediul platformei — nu l-ai setat și nu a fost
      cerut de niciun pas de mai sus.
- [ ] Niciun pas din acest checklist nu ar fi trebuit să-ți cumfirme vreodată
      intrarea pe un cont live. Dacă la vreun punct platforma a încercat sau a
      părut să trimită un ordin către un cont live, STOP și raportează-mi exact
      ce s-a întâmplat — asta ar fi un bypass al P0-ului deja reparat și trebuie
      tratat ca incident, nu ca bug obișnuit.

---

## Raportare

Pentru fiecare secțiune (1-6), spune-mi:
- ✅ / ❌ / neverificat
- Mesajul exact din Journal/Experts pentru pasul relevant (copiere directă, nu
  rezumat) — mai ales pentru secțiunile 3 și 5, unde textul exact confirmă CE
  branch de cod a rulat.
- Orice avertisment sau comportament neașteptat, chiar dacă nu a blocat testul.

Nu voi considera `ApexBridge.mq5` verificat — și nu voi propune merge/deploy —
până nu am acest raport, indiferent de ce spune review-ul Codex pe partea
server-side.

## Cutover de protocol MT5 v2.14

1. Confirmă că nu există utilizatori MT5 activi în producție. Pentru orice
   mediu cu MT5 activ, oprește automatizarea și confirmă oprirea motorului.
   Lasă EA-ul vechi să trimită confirmările și verifică în terminal orice
   ordin fără ACK. Nu muta secretul cât timp există comenzi nerezolvate.
2. Actualizează API-ul și recompilă EA-ul v2.16 din același commit. Noul API
   nu mai livrează ordine fără protocolul v2.16 cu `INSTALL`, `LOGIN` și `SESSION`.
   EA-ul v2.13 indică HTTP 400 în Journal. Răspunsul HTTP conține
   `ERR=upgrade_required` și versiunea, dar binarul v2.13 nu afișează
   corpul răspunsurilor de eroare. Un sync vechi poate confirma ordine din
   coada veche, fără să primească alte ordine.
3. Cu motorul oprit și coada rezolvată, generează un secret nou, lipește-l
   într-o singură instalare v2.16 și verifică sync-ul de pe contul DEMO.
   După reinstalare, repetă rotația dacă ID-ul instalării s-a schimbat.
   Verifică activarea și un ciclu OPEN/CLOSE pe DEMO înainte de reluare.
4. Dacă un ordin livrat nu are confirmare, verifică pozițiile și istoricul la
   broker înainte de a rezolva incidentul. Nu șterge coada pentru a forța
   reconectarea. Conturile REAL și CONTEST rămân excluse.

---

## ApexBridge v2.28: broker time and account currency (DEMO account only)

Steps 1 and 2 work before the server is deployed. Steps 3 to 6 need the server
version that ships with v2.28. Keep a copy of the v2.23.1 `.ex5` for step 6.

1. **Compile.** Open `ApexBridge.mq5` in MetaEditor and press F7.
   - [ ] 0 errors. Write down any warnings.
2. **Offset in the log.** Attach v2.28 to one chart and open the Experts tab.
   - [ ] One line reads `ApexBridge: broker time is UTC+2.00h (7200s)`, or `+3.00h (10800s)`.
   - [ ] It matches Market Watch time minus the current UTC time.
   - [ ] Use a broker on +2 or +3 (most are +2 in winter, +3 in summer).
3. **Accepted by the platform.** Wait for two syncs (about 20 seconds), then open Connect MT5.
   - [ ] ApexBridge 2.28 is detected and there is no "New trades are paused" notice.
4. **A bar closes on time.** Set the EA and the strategy to M5 and start automation.
   - [ ] The chart's newest bar is the current five minutes in UTC, not hours away.
   - [ ] The decision for a bar appears on the first check after it closes (up to 5 minutes later).
5. **A recent deal.** Open and close a 0.01 lot trade, then open Performance or History.
   - [ ] The deal is there within a minute, with the right UTC time.
6. **v2.23.1 is refused.** Attach the old `.ex5` and wait for a sync.
   - [ ] Connect MT5 and the dashboard say "Update ApexBridge to v2.28".
   - [ ] A new trade is refused and nothing opens in MT5.
   - [ ] When a signal fires, the journal shows the same reason.
   - [ ] Closing a position, changing its stop and Emergency stop still work.
   - [ ] Reattach v2.28: the notice disappears after two syncs.
7. **Account currency.** Attach v2.28 to a demo account that is not in USD (for example EUR).
   - [ ] Connect MT5 and the dashboard say "This account is in EUR" and that new trades are paused.
   - [ ] A new trade is refused. Closing a position and changing its stop still work.
   - [ ] Switch back to the USD demo account: the notice disappears after two syncs.
8. **Stops use the symbol's decimals.** Open 0.01 lot of gold with a stop and a target, then move the stop.
   - [ ] The stop and target in MT5 have two decimals (or your broker's own number for gold).
   - [ ] Neither request is rejected with "invalid stops".
9. **Paused by the loss limits.** On the Risk page set the daily loss limit to 0.5%, then let an open demo trade lose more than that.
   - [ ] The Risk page says trading is paused and why, and one notification arrives.
   - [ ] A new trade is refused. Closing the open trade and moving its stop still work.
   - [ ] After removing and reattaching the EA, new trades are still refused.
10. **Two charts, one terminal.** Attach the EA to two charts and close two positions from the platform, one right after the other.
   - [ ] Both close within two syncs. If one had to wait, the Experts tab says so.
11. **A lock left behind.** With the EA removed from every chart, open Tools > Global Variables, set `ApexBridgeExecutionLock` to 1, then attach the EA and close a position from the platform.
   - [ ] The Experts tab says the EA freed a command lock, and the position closes.
12. **All positions count.** On a hedging demo account, open two positions on EURUSD by hand in MetaTrader.
   - [ ] Connect MT5 says there is more than one open position on EURUSD, and a new trade is refused.
   - [ ] The Positions page shows both, and each can be closed from the platform.
   - [ ] Close half of one position in MetaTrader: the Positions page shows the smaller size.

---

## ApexBridge v2.29: chart theme and panel (DEMO account only)

Deploy the server version that ships with v2.29 before installing this EA. An older
server does not list 2.29 among the versions that can recover an interrupted order.
v2.28 keeps working: nothing about syncing or commands changed.

1. **Look.** Attach v2.29 to a chart on the demo account.
   - [ ] The chart takes the Apex4Traders colours and the panel says "Connected" after the first sync.
   - [ ] The panel shows "Demo" and "None on" the chart's symbol.
2. **Open position.** Open a demo trade with a stop and a target from the platform.
   - [ ] The panel's size, stop, target and result match the Trade tab.
   - [ ] The entry, stop and target lines sit on MetaTrader's own trade levels, also after scrolling and zooming.
   - [ ] After moving the stop from the platform, the line and the panel follow.
3. **Problems are visible.** Switch Algo Trading off, then on again.
   - [ ] The panel says "Algo Trading is off", then "Connected".
4. **Your own chart comes back.** Remove the EA from a chart with your own colours and objects.
   - [ ] The colours and the grid return, and your objects are still there.
5. **Off switch.** Set `ApexTheme` and `ApexPanel` to false.
   - [ ] The chart keeps its own look and trades still work.
