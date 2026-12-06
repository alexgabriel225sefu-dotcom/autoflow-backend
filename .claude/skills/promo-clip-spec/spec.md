# Prompt de producție: „Claude · Opus 5.5”

**Clip motion design** · 1920 × 1080 · 60 fps · 14.133 s · cu coloană sonoră originală

> **Scopul documentului.** Descrie clipul complet, secundă cu secundă și element cu element. Cine îl urmează întocmai obține același rezultat fără nicio imagine sau video de referință: aceleași forme, poziții, mărimi, culori, fonturi, timpi și același sunet.
>
> Documentul poate fi dat:
> - unui motion designer (After Effects, Cavalry, Motion);
> - unui dezvoltator (Remotion / React + CSS + SVG, Lottie, Rive);
> - unui agent AI.
>
> Originalul e construit în Remotion (React, CSS, SVG), dar descrierea nu depinde de unealtă.

## Cum folosești promptul

Dacă îl dai unui AI, pune înaintea documentului:

> „Realizează exact clipul descris mai jos. Toate valorile sunt obligatorii. Nu adăuga și nu elimina nimic. Nu schimba textele, culorile, fonturile sau timpii. Dacă un parametru nu apare, valoarea lui e «niciunul»: fără umbră, fără contur, opacitate 1, rotație 0. La final, verifică rezultatul cu lista din secțiunea 6.”

**Reguli pentru executant**
1. Nu „îmbunătăți” nimic. Nu adăuga easing, glow, umbre, cursor care clipește, tranziții sau elemente noi.
2. Animația e definită în **secunde**, nu în cadre. La orice fps, fiecare cadru `n` se evaluează la `t = n / fps`.
3. Textele de pe ecran rămân în engleză, exact cum sunt scrise: majuscule, spații, punctuație.
4. Secțiunile 0–1 dau convențiile și specificațiile globale.
5. Partea A (secțiunile 2–3) spune **ce se vede**, secundă cu secundă. Partea B (secțiunile 4–6) dă **valorile exacte**, sunetul și lista de verificare. Când par să difere, câștigă partea B.

---

## 0. Convenții

| Ce | Convenție |
|---|---|
| Zecimale | cu **punct** (3.2167 s), ca să nu se confunde cu separatorul de liste |
| Timp | secunde de la începutul clipului (t = 0) |
| Coordonate | pixeli de compoziție; originea în colțul stânga-sus; x spre dreapta, y în jos; cadrul = 1920 × 1080 |
| „(x, y)” | centrul elementului, dacă nu se spune altfel |
| Unghiuri | grade; `rotate` pozitiv = sensul acelor de ceasornic; `rotateY` pozitiv = marginea dreaptă se duce în spate; `rotateX` pozitiv = marginea de sus se duce în spate |
| Culori | hex sRGB; `α` = opacitatea culorii (0–1) |
| `mix(A, B, p)` | amestec liniar RGB: A la p = 0, B la p = 1 |
| Text | fiecare text are `line-height = 1 × mărimea fontului`, dacă nu se spune altfel; poziția verticală e dată prin **linia de bază** (baseline) |
| Blur | `σ` = deviația standard a blurului gaussian, în px (ca `filter: blur(σ)` în CSS). La umbre și glow-uri (`box-shadow` / `text-shadow`), „blur B” înseamnă σ = B/2. |

### Tipuri de animație

- **T (traseu măsurat):** o listă de puncte. Între ele se interpolează cu **spline cubic monoton (Fritsch–Carlson)**: curba trece exact prin fiecare punct și nu depășește niciodată valorile vecine. Algoritmul e în Anexa B.
  - În After Effects: un keyframe pe fiecare punct, cu interpolare „Auto Bezier”. Punctele sunt dese (la ~1/30 s), deci diferența față de spline e neglijabilă.
- **K (chei):** interpolare **liniară** între chei. Dacă o cheie are un easing notat (de ex. „easeOut”), easing-ul se aplică segmentului care **ajunge** la acea cheie.
- La ambele tipuri: înainte de primul punct valoarea = primul punct; după ultimul punct valoarea = ultimul punct.
- `ramp(a → b)`: 0 înainte de a, crește liniar, 1 după b. Se poate nota cu easing: `ramp(a → b, easeOut)`.
- `fade(a, b, c, d)`: 0 → 1 între a și b, 1 între b și c, 1 → 0 între c și d (liniar, dacă nu se notează altfel).

### Easing-uri (cubic-bezier)

| Nume | Curbă |
|---|---|
| easeOut | (0.2, 0.7, 0.3, 1) |
| easeInOut („Easy Ease”) | (0.33, 0, 0.67, 1) |
| easeIn | (0.6, 0, 0.9, 0.35) |

### Gradienți radiali

Scriu gradienții radiali așa: centru, semiaxe (px), opriri `culoare α la f`. `f` e distanța față de centru raportată la semiaxă: 0 = centru, 1.0 = marginea formei. Dincolo de ultima oprire, culoarea rămâne cea a ultimei opriri.

---

## 1. Specificații globale

| Parametru | Valoare |
|---|---|
| Rezoluție | 1920 × 1080 px |
| Cadre pe secundă | 60 fps (master). Varianta de 30 fps are exact aceiași timpi. |
| Durată | **14.1333 s** = 848 cadre la 60 fps (424 la 30 fps) |
| Fundal | **#19171a** de la 0 la 11.7 s, apoi **#000000** până la final |
| Tăieturi dure | **3.2167 s**, **5.3833 s**, **11.7 s**: fără tranziție și fără motion blur peste tăietură |
| Sunet | WAV stereo, 48 kHz, 16 bit, pornește la t = 0, ≈ −14 dBFS RMS |

### 1.1 Paletă

| Rol | Hex |
|---|---|
| Fundal general | #19171a |
| Fundal end card | #000000 |
| Alb (cuvintele mari, albul final al semnăturii) | #f4f4f5 |
| Text UI (casetă, meniu, control) | #f2f2f2 |
| Iconițele din casetă | #ffffff |
| Caseta de prompt și meniul | #403c3b |
| Bara de selecție din meniu | #2a292d |
| Cyan (capsula, contururile „Fable”, arcurile de viteză) | #2ef2f0 |
| Cyan închis (insigna „max” aprinsă) | #12c9d6 |
| Miezul dârelor neon | #a9fffb |
| Glow-ul dârelor neon | #12d2dc |
| Albastrul vignetei de intro | #2d35a0 → #3440c8 |
| Fundalul exploziei de like | #1a1e29 |
| Iconițele albastre mici | #4897e5 |
| Inelul aprins al butonului | #77d0fa |
| Roz semnătură | #ff9396 |
| Roșu închis (literă „întoarsă”) | #4a2324 |

### 1.2 Fonturi

- **Roboto Regular (400)** pentru tot textul, cu excepția semnăturii. Fallback: „Helvetica Neue”, Arial.
- **Inter Regular (400)** doar pentru „Anthropic”.
- Fără bold și fără italic. Kerning implicit; spațiere între litere 0, dacă nu se spune altfel.
- La Roboto cu `line-height 1`, linia de bază e la **0.8415 × mărimea fontului** sub marginea de sus a casetei de text.

### 1.3 Textele exacte

| Rol | Text |
|---|---|
| Propoziția scrisă de capsulă, apoi ștearsă | `Hey Claude, can you help.....` (29 caractere, 5 puncte) |
| Propoziția tastată | `Show me what Opus 5.5 can do` |
| Versiunea din bara casetei | `5.5` |
| Rândurile meniului | `Sonnet 5` · `Fable 5.1` · `Opus 5.5`, plus insigna `max` după ultimul |
| Controlul segmentat | `Chat` · `Cowork` · `Claude Code` |
| Cuvântul de pe neon | `Opus` |
| Cuvântul care iese din linie | `Fable` |
| Cuvântul care se rostogolește | `Sonnet` |
| Call to action | `TRY CLAUDE` |
| Semnătura | `Anthropic` |

### 1.4 Ordinea straturilor (de jos în sus)

1. Culoarea de fundal.
2. Luminile moi ale scenelor, în ordinea S1 → S6: vigneta de intro și luminile din spatele casetei, orizontul, lumina albastră, haloul violet, luminile din S5, fundalul exploziei și luminile indigo.
3. Elementele scenelor, în ordinea S1 → S7. Când două scene se suprapun, cea mai târzie e deasupra: controlul peste caseta care iese, dârele peste controlul care iese, bila peste „Opus”, „Fable” peste liniuță.
4. S7 are fundal negru opac propriu și acoperă tot de la 11.7 s.

### 1.5 Motion blur

- **Tip:** supersampling temporal, ca Motion Blur din After Effects. Fiecare cadru e media a **N** randări la momente egal distanțate pe o fereastră de **1/72 s centrată** pe timpul cadrului (de la t − 1/144 la t + 1/144).
  - Echivalent AE la 60 fps: shutter angle 300°, shutter phase −150°.
  - Echivalent AE la 30 fps: shutter angle 150°, shutter phase −75°.
  - Media e egală pentru toate randările: randarea k se pune peste cele dinainte cu opacitate 1/k.
- **Tăieturile:** dacă o tăietură cade în fereastră, fereastra se oprește la tăietură. Nu amesteca două planuri.
- Motion blur-ul e activ **numai** în intervalele de mai jos. În rest cadrele sunt clare.

| Interval (s) | N | Moment |
|---|---|---|
| 0.00–0.36 | 8 | zoom-out-ul casetei |
| 2.06–2.17 | 8 | kick-ul de cameră |
| 2.44–2.78 | 12 | whip-ul vertical |
| 4.18–4.47 | 12 | ieșirea controlului |
| 4.47–4.64 | 10 | „Opus” pe curbă |
| 5.28–5.3833 | 6 | whip-ul de dinaintea tăieturii |
| 5.50–5.90 | 8 | rotirea „Opus”, bila se umflă |
| 6.05–6.42 | 10 | căderea bilei |
| 6.42–6.86 | 6 | literele „Fable” |
| 6.90–7.12 | 6 | cuvintele care se rostogolesc |
| 7.80–8.40 | 12 | „Sonnet” iese, iconița like intră |
| 9.50–9.85 | 8 | butonul și eticheta alunecă |
| 11.70–11.92 | 10 | intrarea literei „A” |

- **Blur direcțional**, separat de motion blur: unele elemente rapide primesc un blur gaussian pe o singură axă, cu σ = min(max, |v| × 0.0013) px, unde v e viteza în px/s. Fiecare element își are formula în secțiunea lui. În AE: Directional Blur, sau Gaussian Blur cu „Blur Dimensions” pe o axă.

---

# PARTEA A — CE SE VEDE

## 2. Harta clipului

| # | Interval (s) | Scena |
|---|---|---|
| S1 | 0.00–2.80 | Caseta de prompt: zoom-out, capsula cyan scrie, backspace, tastare, meniul de modele, whip în sus |
| S2 | 2.40–4.50 | Controlul segmentat „Chat / Cowork / Claude Code”: urcă, tăietură cu zoom, pilula trece pe „Claude Code”, iese pe stânga |
| S3 | 4.10–5.78 | Dâre neon cyan și cuvântul „Opus”; tăietură cu zoom; „Opus” se răsucește 3D și se strânge |
| S4 | 5.60–6.80 | Bila albă, arcurile de viteză, căderea pe o liniuță |
| S5 | 6.40–8.25 | „Fable” țâșnește din liniuță; „Sonnet” se rostogolește și iese pe sus |
| S6 | 8.11–11.70 | Butonul like, explozia de like-uri, „TRY CLAUDE” |
| S7 | 11.70–14.133 | End card negru: „Anthropic” literă cu literă, din roz în alb |

**Stil general:** UI întunecat, minimalist, inspirat de interfața Claude. Mișcări de cameră rapide (whip) care aterizează moale, tăieturi dure pe beat, accente cyan, albastre și indigo. Muzica e electronică, în half-time, la 150 BPM, în La minor.

## 3. Cronologie secundă cu secundă

### Secunda 0 (0.000 → 1.000)

- **0.000**: Primul cadru. Caseta de prompt e mărită de 4.2× în jurul punctului (966.5, 568) și acoperă tot ecranul cu gri cald #403c3b. Totul e blurat, cu σ = 26 px.
- **0.000 → 0.467**: Zoom-out foarte rapid, cu decelerare puternică. Scara casetei:
  - 4.2 la 0;
  - 1.85 la 0.033;
  - 1.4 la 0.1;
  - 1.14 la 0.2;
  - 1.046 la 0.3;
  - 1.0 la 0.467.

  Centrul casetei rămâne fix în (966.5, 568). Blurul scade la 0 până la 0.37 s.
- **0.000 → 0.540**: Pe marginile cadrului apare o vignetă albastră, iar în centru un halou alb difuz. Opacitatea lor ajunge la 1 la 0.2 s, apoi scade la 0 până la 0.54 s. Se văd doar în jurul casetei care se micșorează.
- **0.080 → 0.370**: Capsula cyan („scriitorul”) intră din dreapta-sus, rotită −38°. Plonjează și aleargă spre stânga pe linia textului.
  - Pe unde trece, dezvăluie textul **„Hey Claude, can you help.....”** de la dreapta la stânga.
  - Literele abia apărute sunt cyan și devin albe la 70 px în urma capsulei.
  - Capsula e vizibilă între 0.11 și 0.37 s.
- **0.100 → 0.375**: Cele 9 iconițe din bara de jos urcă în casetă una după alta, de la stânga la dreapta: plus, glob, pensulă, imagine, „A”, „5.5”, punct, microfon, trimite. Fiecare urcă 130 px în 0.09 s (easeOut).
- **0.370 → 0.470**: Nuanța cyan rămasă pe primele litere se stinge. Textul devine complet #f2f2f2.
- **0.467 → 0.567**: Caseta stă pe loc la scara 1.0, cu marginea stângă la 222–224 și cea de sus la 416. Ocupă x 222 → 1711 și y 416 → 720.
- **0.567 → 1.133**: Camera împinge lent și continuu spre dreapta și în față. Caseta ajunge la stânga 367.5, sus 384 și scara 1.16.
- **0.633 → 0.800**: Backspace care accelerează. Caractere rămase:
  - 29 la 0.633;
  - 27 la 0.667;
  - 17 la 0.7;
  - 12 la 0.733;
  - 4 la 0.767;
  - 1 la 0.8 („H”).
- **0.817**: „H” e înlocuit de „S”. Începe tastarea.
- **0.825**: Apare cursorul, o bară fixă de 3.5 × 64 px, #f2f2f2. **Nu clipește.**
- **0.833 → 1.000**: Se tastează rapid **„Show me what Opus 5.5 can do”**:

  | t (s) | Text afișat |
  |---|---|
  | 0.833 | „S” |
  | 0.867 | „Sho” |
  | 0.9 | „Show me w” |
  | 0.933 | „Show me what Opu” |
  | 0.967 | „Show me what Opus 5.5” |
  | 1.0 | „Show me what Opus 5.5 can” |

### Secunda 1 (1.000 → 2.000)

- **1.000 → 1.100**: Tastarea se termină:
  - 1.033: „…can ”;
  - 1.067: „…can do”;
  - 1.1: „…can do ”, cu un spațiu la final, deci cursorul sare un spațiu la dreapta.
- **1.133 → 1.500**: Camera își schimbă direcția. Caseta alunecă spre stânga și în sus (stânga 367 → 132, sus 384 → 278) și crește la scara 1.234. În cadru ajunge partea stângă a casetei, cu bara de iconițe și selectorul „5.5”.
- **1.380 → 1.740**: În zona în care se va deschide meniul apare o lumină albă difuză, la maxim între 1.52 și 1.58 s.
- **1.520 → 1.660**: Meniul de modele se desfășoară în jos de sub „5.5”, ca o jaluzea, iar blurul lui scade de la 6 px la 0.
  - Rândurile: „Sonnet 5”, „Fable 5.1”, „Opus 5.5 max”.
  - Primul rând e evidențiat.
- **1.500 → 2.000**: Camera continuă spre stânga și în sus, decelerând: stânga 132 → 10, sus 278 → 182, scara 1.234 → 1.273.
- **1.930 → 1.985**: Evidențierea coboară pe „Fable 5.1” (easeInOut).
- **1.930 → 2.120**: Sub meniu apare o lumină albastră mare.

### Secunda 2 (2.000 → 3.000)

- **2.000 → 2.050**: Evidențierea coboară pe „Opus 5.5” (easeInOut).
- **2.030 → 2.070**: Insigna „max” trece din gri #cfcfcf în cyan #12c9d6.
- **2.000 → 2.167**: Kick de cameră: caseta sare în sus (sus 182 → 96), cu motion blur între 2.06 și 2.17 s.
- **2.167 → 2.400**: Caseta continuă să urce lent (sus 96 → 45), iar scara scade ușor, de la 1.276 la 1.264.
- **2.400 → 2.800**: **Whip vertical.** Caseta țâșnește în sus, afară din cadru. Marginea de sus trece prin:
  - 45 la 2.4;
  - 2 la 2.467;
  - −121 la 2.6;
  - −440 la 2.7;
  - −950 la 2.8.

  Caseta are blur vertical și se estompează până la 30% opacitate (2.467 → 2.7). Meniul dispare între 2.45 și 2.62 s, iar lumina albastră între 2.4 și 2.62 s.
- **2.400 → 3.217**: De jos urcă un control segmentat lat, în formă de pastilă, cu **„Chat” · „Cowork” · „Claude Code”**. Pilula de selecție stă pe „Cowork”.
  - Centrul controlului: (966, 1290) → (958, 984) la 2.6 → (934, 773.5) la 2.8. Controlul decelerează și derivă spre stânga.
  - La baza cadrului apare arcul albastru al unui „orizont de planetă” (2.42–3.22 s).

### Secunda 3 (3.000 → 4.000)

- **3.000 → 3.217**: Controlul ajunge la (873, 649) la 3.0 s și la (762, 571.5) la 3.2167 s. Orizontul se stinge.
- **3.2167: TĂIETURĂ.** Controlul apare mărit de 2.107×, centrat în (690, 626). În cadru se văd „Cowork” și „Claude Code”.
  - Controlul continuă spre stânga: x = 445 la 3.4, 186 la 3.6, 29 la 3.8.
- **3.217 → 3.567**: Pilula alunecă de pe „Cowork” pe „Claude Code” și se lățește: centrul local 667 → 1085, lățimea 268 → 394. Cât timp merge repede e blurată, până la 9 px.
- **3.460 → 3.580**: Pilula trece din gri în albastru-lavandă (#6370d6 → #6c77d8).
- **3.370 → 4.100**: Din capătul drept al șinei crește spre stânga o umplere albastră. Marginea ei merge de la 100% la 57.5% din lățime: 82% la 3.467 s, 62.7% la 3.733 s.

### Secunda 4 (4.000 → 5.000)

- **4.000 → 4.467**: Controlul accelerează și iese pe stânga, cu blur orizontal. Centrul x:
  - −57 la 4.0;
  - −240 la 4.2;
  - −772 la 4.4;
  - −1129 la 4.467.

  Între 4.17 și 4.47 s devine aproape transparent.
- **4.120 → 5.080**: Din colțul dreapta-sus intră două grupuri de dâre neon cyan, fiecare cu două linii paralele. Se curbează în jos și aleargă spre stânga pe două trasee aproape orizontale:
  - grupul de sus, la y ≈ 430–462; capul pornește la 4.12 s;
  - grupul de jos, la y ≈ 646–680; capul pornește la 4.30 s.

  Cozile vin după capete.
- **4.350 → 4.833**: Cuvântul **„Opus”** (alb, 83 px) călărește dâra de sus:
  - intră din dreapta-sus la (2032, 75), rotit −48°;
  - trece prin (1804, 327) la 4.5 s, rotit −45°;
  - trece prin (1598, 474) la 4.6 s, rotit −25°;
  - ajunge orizontal la (1199, 560) la 4.833 s.
- **4.833 → 5.000**: „Opus” glisează lent spre stânga (x 1199 → 1047).

### Secunda 5 (5.000 → 6.000)

- **5.000 → 5.383**: „Opus” continuă spre stânga (x 1047 → 943 la 5.2 → 805 la 5.383) și accelerează la final.
  - Din dreapta intră o lumină mare, albastru-închis; centrul ei trece de la x 2250 la 1420 între 5.15 și 5.383 s.
  - Dârele au dispărut de la 5.1 s.
- **5.3833: TĂIETURĂ.** Cadru mai strâns, cu zoom 1.42×. „Opus” e în (1166, 547), cu un halou alb eliptic în jur. Lumina albastră e la x = 1190.
- **5.400 → 5.600**: „Opus” alunecă spre stânga și începe să se rotească: pe axa Y până la 40°, în plan până la 9.9° (sens orar). Urcă puțin, până la (1053, 462) la 5.6 s.
- **5.600 → 5.770**: „Opus” se prăbușește în sus, spre centru.
  - Ajunge în (934, 186), rotit 70° în plan și 85° pe Y, la scara 0.25.
  - În același timp se strânge: literele se înghesuie, se îngroașă cu un contur alb de 14 px, se blurează și se rotesc fiecare altfel.
  - Dispare la 5.77 s.
  - Lumina albastră iese pe stânga (x −200 la 5.74 s).
- **5.620 → 6.133**: În (951.5, 609.5) crește o liniuță albă orizontală, groasă de 9 px, de la 0 la 239 px.
- **5.640 → 6.040**: Patru arcuri cyan de viteză, două în stânga și două în dreapta, trec de jos în sus pe lângă bilă.
- **5.715 → 5.767**: În (934, 198) apare un disc gri (#c9c9cc) cu Ø 50, peste care e „Opus” mototolit și rotit. Discul se umflă într-o bilă albă: Ø 143 la 5.767 s. Devine alb între 5.742 și 5.765 s.
- **5.767 → 5.967**: Bila plutește ușor în sus (y 184 → 165.4). Diametrul maxim, 152, e atins la 5.83–5.87 s. În jurul ei strălucește un halou violet (5.73–6.22 s).

### Secunda 6 (6.000 → 7.000)

- **6.000 → 6.390**: Bila cade accelerat pe liniuță: y 167 → 265 (6.2) → 405 (6.3) → 604 (6.39). Se micșorează (Ø 115 → 40) și se alungește vertical până la 1.16× (6.15–6.36 s).
- **6.390: IMPACT.** Bila dispare în liniuță, iar strălucirea liniuței pulsează (6.37–6.55 s).
- **6.430 → 6.660**: Din liniuță țâșnește în sus **„Fable”** (106 px), ca un ghem de contururi cyan subțiri care se descâlcesc.
  - Crește de la 0.55× la 1×.
  - Devine alb între 6.47 și 6.53 s.
  - Urcă până la y ≈ 365 (6.6 s), cu literele așezate pe un arc.
- **6.450 → 6.760**: Liniuța se micșorează simetric, de la 239 px la 0.
- **6.600 → 6.900**: „Fable” cade înapoi (y 563 la 6.833 s). Literele sar alternativ: F, b, e în jos; a, l în sus. Se așază între 6.8 și 6.9 s.
- **6.760 → 7.380**: În spate urcă o lumină indigo mare (centrul y 640 → 330).
- **6.900 → 7.130**: „Fable” urcă (y 556 → 452 la 7.1 s), se estompează și se întunecă.
- **6.950 → 7.070**: De jos intră **„Sonnet”** (104 px), y 650 → 578.5. Trece din gri-închis semitransparent în alb.

### Secunda 7 (7.000 → 8.000)

- **7.000 → 7.500**: „Sonnet” urcă decelerând (y 612 → 526), centrat pe x = 925.
- **7.500 → 8.000**: „Sonnet” accelerează în sus: y 526 → 438.5 (7.8) → 294 (8.0).
  - Între 7.93 și 8.1 s deviază puțin spre stânga (x 925 → 911 → 920).
  - De la 7.7 s are blur vertical.

### Secunda 8 (8.000 → 9.000)

- **8.000 → 8.200**: „Sonnet” iese pe sus (y −110 la 8.2 s).
- **8.140 → 8.600**: De jos urcă o iconiță albă „thumbs up” de 124 px, la x = 935.5. y trece prin:
  - 1190 la 8.14;
  - 915 la 8.2;
  - 779 la 8.3;
  - 696.5 la 8.4;
  - 599 la 8.6.
- **8.270 → 8.370**: În jurul iconiței apare un inel gri subțire, cu raza 118 px, deschis la orele 3 și 9. Inelul crește de la 72% la 100% (easeOut).
- **8.500 → 8.870**: **Explozia de like:**
  - inelul fulgeră albastru-deschis (#77d0fa), cu halou;
  - în spatele butonului pulsează o lumină alb-albăstruie, la maxim la 8.667 s;
  - fundalul devine bleumarin (#1a1e29), cu lumină albastră în colțurile stânga-sus și dreapta-jos (8.55–9.16 s);
  - în jur apar șase iconițe albastre „thumbs up” (#4897e5, 92 px): cresc până la 1.12×, revin la 1× (8.6–8.7 s), apoi plutesc în sus.
- **8.600 → 9.000**: Butonul decelerează până la y = 517.5.

### Secunda 9 (9.000 → 10.000)

- **8.990 → 9.170**: Cele șase iconițe albastre dispar treptat. Fundalul revine la #19171a (9.16 s).
- **9.060 → 9.500**: În dreapta butonului apare **„TRY CLAUDE”** (81 px), centrat la x ≈ 1430 și y = 517. Culoarea trece de la aproape invizibil (#1f1e23) la alb.
- **9.070 → 10.000**: Butonul și eticheta alunecă împreună spre stânga, cel mai repede în jurul lui 9.67 s. Butonul merge de la x 931 la 632.5, iar centrul etichetei de la 1430 la 1132.
- **9.250 → 10.550**: Două lumini indigo, una deasupra și una sub etichetă, formează o clepsidră difuză și trec de la dreapta la stânga (x 1620 → 380). Când trec prin spatele butonului (≈ 10.0–10.3 s, maxim la ≈ 10.1 s), iconița și inelul capătă o nuanță lavandă.

### Secundele 10–11 (10.000 → 11.700)

- **10.000 → 11.700**: Cadru aproape static. Butonul se mai așază puțin: x 632.5 → 614.3 (10.2) → 604.9 (10.6) → 600.6 (11.7), cu y = 508.2. Eticheta ajunge centrată la x ≈ 1108. Inelul e gri-deschis.
- **11.120 → 11.700**: În sunet crește un riser care anunță tăietura.

### Secunda 11.7 → 12 (end card)

- **11.700: TĂIETURĂ la negru (#000000).** În sunet: impact mare, kick, crash și sub.
- **11.700 → 12.250**: Prima literă, **„A”**, intră din stânga aproape din profil (rotateY 86°) și foarte mare (4.2×).
  - Culoarea trece din roșu-închis (#4a2324) în roz (#ff9396).
  - Litera trece de locul ei, revine și se așază la 1× la 12.2 s.
- **11.755**: Apare ultima literă, **„c”**: alb-stins, mărită 2.1×, rotită 28° (și 40° pe axa Y), la ≈ 130 px în dreapta locului ei. Se rotește și se așază până la 12.35 s. Devine roz între 11.95 și 12.6 s.
- **11.880**: Încep să cadă literele din mijloc (continuă în secunda 12).

### Secunda 12 (12.000 → 13.000)

- **11.880 → 12.860**: Literele din mijloc cad de sus una după alta, rotindu-se la loc. Pornesc la:
  - n: 11.88;
  - t: 11.965;
  - h: 12.05;
  - r: 12.16;
  - o: 12.271;
  - p: 12.385;
  - i: 12.5.
- **≈ 12.860**: **„Anthropic”** e complet: roz #ff9396, Inter 66 px, centrat pe x = 961.5, cu linia de bază la y = 599.
- **12.800 →**: Începe trecerea de la roz la alb, de la stânga la dreapta.

### Secunda 13 (13.000 → 14.133)

- **12.8 → 14.1**: Literele se albesc treptat. La 14.1 s, „A” e complet alb, iar ultimele litere sunt încă mai mult roz („c” are doar 16% alb). Valorile sunt în §4.7.
- **13.683 → 14.133**: Sunetul se stinge în ultimele 0.45 s. Clipul se termină la 14.1333 s.

---

# PARTEA B — VALORI EXACTE

## 4. Specificații pe scene

### 4.1 S1: Caseta de prompt (vizibilă 0 → 2.8 s)

**Spațiul casetei.** Caseta și tot ce ține de ea formează un grup: textul, iconițele, capsula, meniul și luminile din spatele casetei.
- Coordonatele din grup sunt „px casetă”, cu originea în colțul stânga-sus al casetei.
- Grupul se transformă cu `translate(stânga, sus)`, apoi `scale(s)`, cu originea transformării în colțul stânga-sus.

**Caseta.** Dreptunghi 1489 × 304 px casetă, colțuri cu raza 40, umplut cu #403c3b. Fără contur și fără umbră.

**Camera, 0 → 0.467 s.** Scalare în jurul punctului de ecran (966.5, 568): `stânga = 966.5 − 744.5·s`, `sus = 568 − 152·s`. Valorile lui s (T):

| t | 0 | 0.033 | 0.067 | 0.1 | 0.133 | 0.167 | 0.2 | 0.233 | 0.267 | 0.3 | 0.333 | 0.367 | 0.4 | 0.433 | 0.467 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| s | 4.2 | 1.85 | 1.62 | 1.4 | 1.26 | 1.19 | 1.14 | 1.1 | 1.066 | 1.046 | 1.031 | 1.013 | 1.007 | 1.003 | 1.0 |

**Camera, 0.567 → 2.8 s** (T, în continuarea aceleiași curbe). La 0.467 s grupul are stânga 222 și sus 416.

| t | stânga | sus | t | stânga | sus | t | stânga | sus |
|---|---|---|---|---|---|---|---|---|
| 0.567 | 224 | 416 | 1.333 | 249 | 328 | 2.1 | 1 | 124 |
| 0.6 | 229 | 415 | 1.367 | 222 | 316 | 2.133 | −1 | 104 |
| 0.633 | 237 | 413 | 1.4 | 194 | 305 | 2.167 | ≈ −1.8 | 96 |
| 0.667 | 250 | 410 | 1.433 | 171 | 294 | 2.2 | −2 | 93 |
| 0.7 | 264 | 407 | 1.467 | 151 | 286 | 2.233 | −2 | 88 |
| 0.733 | 280 | 404 | 1.5 | 132 | 278 | 2.267 | −2 | 82 |
| 0.767 | 294 | 401 | 1.533 | 116 | 272 | 2.3 | −2 | 75 |
| 0.8 | 307 | 398 | 1.567 | 101 | 265 | 2.333 | −2 | 67 |
| 0.833 | 317 | 396 | 1.6 | 89 | 260 | 2.367 | −2 | 57 |
| 0.867 | 326 | 394 | 1.633 | 78 | 256 | 2.4 | −2 | 45 |
| 0.9 | 335 | 392 | 1.667 | 67 | 251 | 2.433 | −2 | 26 |
| 0.933 | 342 | 390 | 1.7 | 58 | 246 | 2.467 | −2 | 2 |
| 0.967 | 348 | 389 | 1.733 | 50 | 242 | 2.5 | −2 | −26 |
| 1.0 | 354 | 388 | 1.767 | 43 | 236 | 2.533 | −2 | −46 |
| 1.033 | 358 | 387 | 1.8 | 36 | 231 | 2.567 | −2 | −73 |
| 1.067 | 362 | 386 | 1.833 | 30 | 225 | 2.6 | −2 | −121 |
| 1.1 | 365 | 384.5 | 1.867 | 25 | 218 | 2.633 | −2 | −177 |
| 1.133 | 367.5 | 384 | 1.9 | 21 | 211 | 2.667 | −2 | −290 |
| 1.167 | 367 | 382 | 1.933 | 16 | 203 | 2.7 | −2 | −440 |
| 1.2 | 357 | 376 | 1.967 | 13 | 194 | 2.733 | −2 | −620 |
| 1.233 | 339 | 367 | 2.0 | 10 | 182 | 2.8 | −2 | −950 |
| 1.267 | 312 | 355 | 2.033 | 7 | 170 | | | |
| 1.3 | 282 | 342 | 2.067 | 4 | 151 | | | |

Scara grupului, 0.567 → 2.8 s (T):

| t | 0.567 | 0.7 | 0.8 | 0.9 | 1.0 | 1.1 | 1.2 | 1.3 | 1.4 | 1.5 | 1.6 | 1.7 | 1.8 | 1.9 | 2.0 | 2.1 | 2.2 | 2.3 | 2.4 | 2.5 | 2.8 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| s | 1.0 | 1.046 | 1.092 | 1.122 | 1.142 | 1.158 | 1.167 | 1.181 | 1.207 | 1.234 | 1.25 | 1.257 | 1.262 | 1.27 | 1.273 | 1.278 | 1.276 | 1.272 | 1.264 | 1.26 | 1.26 |

**Blurul de intro** (K), aplicat grupului casetei, dar nu luminilor de fundal:

| t | 0 | 0.067 | 0.1 | 0.133 | 0.167 | 0.2 | 0.233 | 0.267 | 0.3 | 0.333 | 0.37 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| σ (px) | 26 | 17 | 12 | 8.5 | 6.5 | 4.8 | 3.4 | 2.4 | 1.5 | 0.7 | 0 |

**Fundalul de intro.** Stă pe tot ecranul, în spatele casetei. Opacitatea (K):

| t | 0 | 0.033 | 0.067 | 0.1 | 0.133 | 0.167 | 0.2 | 0.233 | 0.267 | 0.3 | 0.333 | 0.367 | 0.4 | 0.433 | 0.467 | 0.5 | 0.54 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| α | 0 | 0.08 | 0.22 | 0.51 | 0.76 | 0.94 | 1 | 0.98 | 0.91 | 0.73 | 0.59 | 0.4 | 0.28 | 0.17 | 0.1 | 0.055 | 0 |

Fundalul are două straturi:
- **Vignetă**: gradient radial eliptic, centru (960, 561.6), semiaxe (1152, 820.8). Opriri:
  - transparent de la 0 la 0.64;
  - #2d35a0 α 0.55 la 0.86;
  - #3440c8 α 0.8 la 1.0 și dincolo (colțurile).
- **Halou**: gradient radial eliptic, centru (960, 540), semiaxe (422.4, 410.4). Opriri: alb α 0.2 la 0 → α 0.1 la 0.45 → α 0 la 1.0.

**Luminile din spatele casetei.** Sunt în spațiul casetei, desenate sub casetă.
- **Albă**: cerc cu raza 300, centru (775, 350) px casetă, adică în zona în care se deschide meniul. Opriri: alb α 0.14 la 0 → α 0.07 la 0.566 → α 0 la 0.99. Opacitate `0.5 × fade(1.38, 1.52, 1.58, 1.74)`.
- **Albastră**: elipsă cu semiaxele (620, 380), centru (775, 640) px casetă. Opriri: #2b52e0 α 0.85 la 0 → #1f3fae α 0.55 la 0.30 → #16235e α 0.25 la 0.62 → α 0 la 1.0. Opacitate `fade(1.93, 2.12, 2.4, 2.62, easeInOut)`.

**Capsula cyan („scriitorul”)** e în spațiul casetei, deasupra textului.
- Formă: capsulă cu înălțimea 36, lungimea L și capetele complet rotunjite. E centrată în (x, y) și rotită cu unghiul r.
- Umplere: gradient liniar pe lungime, #2ef2f0 → #1fd8f2.
- Glow: două umbre fără offset: blur 18, extindere 6, #2ef2f0 α 0.75; blur 70, extindere 26, #1ab8ff α 0.35.
- Toată capsula are un blur σ = 1.5.
- Opacitate `fade(0.11, 0.135, 0.32, 0.37)`.
- Traiectorie (T):

| t | 0.08 | 0.133 | 0.167 | 0.2 | 0.233 | 0.267 | 0.3 | 0.333 | 0.37 |
|---|---|---|---|---|---|---|---|---|---|
| x | 1330 | 1017 | 699 | 518 | 335 | 232 | 155 | 114 | 58 |
| y | −70 | 32 | 80 | 94 | 88 | 76 | 76 | 76 | 76 |
| r (°) | −38 | −30 | −20 | −12 | −4 | 0 | 0 | 0 | 0 |
| L | 150 | 160 | 150 | 135 | 115 | 100 | 86 | 74 | 60 |

**Dezvăluirea textului.** Cât timp t < 0.37:
- textul e vizibil numai **la dreapta** lui `Xr = x + 0.18·L` (px casetă);
- culoarea textului e un gradient orizontal: #2ef2f0 între Xr − 10 și Xr + 8, apoi trece liniar în #f2f2f2 până la Xr + 70.

De la 0.37 textul e vizibil complet. Marginea cyan rămâne fixă la x = 58, iar intensitatea ei scade liniar de la 1 la 0 între 0.37 și 0.47. Culoarea cyan de atunci = `mix(#f2f2f2, #2ef2f0, intensitate)`.

**Textul din casetă.**
- Roboto 400, 61 px, #f2f2f2, pe un singur rând.
- Începe la x = 51 px casetă, cu linia de bază la y = 98.
- Conținutul în timp:
  - **0 → 0.633**: `Hey Claude, can you help.....`
  - **0.633 → 0.817**: primele `n` caractere ale aceluiași text, unde `n = round(1 + k·28)`. k (K): 0.633: 1 · 0.667: 24/26 · 0.7: 15/26 · 0.733: 10/26 · 0.767: 3/26 · 0.8: 0. Rezultă 29 → 27 → 17 → 12 → 4 → 1 caractere („H”).
  - **de la 0.817**: primele `n` caractere din `Show me what Opus 5.5 can do ` (29 caractere, **cu spațiu final**), unde `n = max(1, round(p·29))`. p (T): 0.817: 1/34 · 0.833: 1/34 · 0.867: 3/34 · 0.9: 11/34 · 0.933: 19/34 · 0.967: 25/34 · 1.0: 29/34 · 1.033: 31/34 · 1.067: 33/34 · 1.1: 1.
- **Cursorul**, de la t ≥ 0.825: bară de 3.5 × 64 px, #f2f2f2, la 5 px după ultimul caracter. Marginea de sus e la 4 px deasupra marginii de sus a rândului de text (y = 98 − 51.3 − 4 ≈ 42.7 px casetă). **Nu clipește.**

**Bara de iconițe.** Toate iconițele sunt albe (#ffffff) și sunt **decupate de forma casetei**: dispar când ies din ea. Formele sunt în Anexa A. Mărimea e latura pătratului iconiței; grosimea e cea a liniilor, în px.

| # | Iconiță | Centru (px casetă) | Mărime | Grosime | Pornește la (s) |
|---|---|---|---|---|---|
| 1 | plus | (82, 239) | 66 | 8.25 | 0.100 |
| 2 | glob | (183, 239) | 68 | 3.4 | 0.115 |
| 3 | pensulă | (279, 240) | 58 | 3.8 | 0.130 |
| 4 | imagine cu scânteie și cursor | (377, 236) | 70 | 4.55 | 0.150 |
| 5 | „A” de tip App Store | (480, 231) | 72 | 6.5 | 0.170 |
| 6 | text `5.5` și un inel mic | vezi mai jos | — | — | 0.200 |
| 7 | punct plin | (1228, 224) | Ø 54 | — | 0.265 |
| 8 | microfon | (1308, 211) | 72 | 5.0 | 0.275 |
| 9 | trimite: cerc alb cu săgeată neagră în sus | (1408, 201) | Ø 78 | săgeata 7.0 | 0.285 |

Detalii pentru iconița 6:
- `5.5`: Roboto 68 px, #ffffff, comprimat orizontal la 84% (scaleX 0.84 față de marginea stângă). Începe la x = 545, cu linia de bază la y = 245.
- Inelul: centru (638, 214), diametru exterior 20, contur alb de 4.5 px, fără umplere.

**Apariția iconițelor.** Fiecare iconiță pornește cu **130 px mai jos** și urcă la locul ei în 0.09 s (easeOut), de la momentul din tabel.

**Meniul de modele** e în spațiul casetei, deasupra iconițelor. **Nu** e decupat de casetă.
- Dreptunghi: stânga 574, sus 293, 402 × 328, raza colțurilor 24, umplut cu #403c3b.
- Umbră: offset y 18, blur 40, negru α 0.35.
- **Desfășurare:** se vede doar partea de sus, pe o înălțime `open × 328`, cu `open = ramp(1.53 → 1.66, easeOut)`. Blurul scade liniar de la 6 la 0 între 1.53 și 1.66.
- **Opacitate:** `fade(1.52, 1.60, 2.45, 2.62)`.
- **Rândurile:** `Sonnet 5`, `Fable 5.1`, `Opus 5.5`, cu Roboto 47 px, #f2f2f2, de la x = 37 în meniu. Centrele rândurilor sunt la y = 62 / 161 / 262, iar liniile de bază la 72.4 / 171.4 / 272.4.
- **Insigna `max`:** după „Opus 5.5”, la 13 px distanță. Roboto 27 px, aliniată pe linia de bază, apoi ridicată cu 10 px. Culoarea: `mix(#cfcfcf, #12c9d6, ramp(2.03 → 2.07))`.
- **Bara de selecție:** de la x = 9 la x = 393 (lățime 384), înălțime 96, raza colțurilor 20, umplută cu #2a292d. E sub text, centrată vertical pe rândul selectat.
  - Rândul selectat (K): 1.6: 0 · 1.93: 0 · 1.985: 1 (easeInOut) · 2.0: 1 · 2.05: 2 (easeInOut).
  - Valorile fracționare mută bara liniar între centrele rândurilor.

**Whip-ul și ieșirea.**
- Opacitatea grupului casetei (K): 2.467: 1 · 2.5: 0.9 · 2.533: 0.79 · 2.567: 0.77 · 2.6: 0.67 · 2.633: 0.54 · 2.7: 0.3.
- Blur vertical pentru t > 2.4: `σ = min(12, |v_sus| × 0.0013)`, unde `v_sus` e viteza valorii „sus”, în px/s.
- Scena dispare la 2.8 s.

### 4.2 S2: Controlul segmentat (vizibil 2.4 → 4.5 s)

**Forma**, în px locali, cu originea în colțul stânga-sus al controlului:
- **Șina:** 1309 × 205, capete complet rotunjite (raza 102.5).
  - Umplere: gradient liniar la 160°, #2e2d31 (0%) → #29282c (55%) → #252428 (100%).
  - Contur interior de 2 px, alb α 0.05.
  - Umbră: offset y 10, blur 30, negru α 0.25.
- **Etichetele:** Roboto 57 px, #f2f2f2, centrate pe x = **168 / 658 / 1090.6** („Chat”, „Cowork”, „Claude Code”), cu linia de bază la y = 120.3.
- **Pilula:** înălțime 150, sus la y = 27.5, capete rotunjite (raza 75), desenată **sub etichete**.
  - Pe fiecare segment: „Chat” lățime 220, centru 168; „Cowork” lățime 265.2, centru 658; „Claude Code” lățime 393.9, centru 1084.6. Pe „Claude Code” pilula atinge capătul drept al șinei.
  - Umplere: gradient liniar la 100°, de la culoarea A la culoarea B:
    - gri: A #59585c, B #4e4d51;
    - albastru: A #6370d6, B #6c77d8;
    - între ele: `mix(gri, albastru, ramp(3.46 → 3.58))`.
  - Contur interior de 1.5 px: alb α 0.05 când e gri; #a0aaff α 0.18 când albastrul trece de 0.5.

**Pilula în timp.** Centrul și lățimea (T). Înainte de 3.2167 s: centrul 667.3, lățimea 268.

| t | 3.2167 | 3.3 | 3.367 | 3.4 | 3.433 | 3.467 | 3.5 | 3.533 | 3.567 |
|---|---|---|---|---|---|---|---|---|---|
| centru | 667.3 | 705.4 | 750.9 | 790.0 | 864.3 | 938.7 | 1013.0 | 1064.1 | 1084.6 |
| lățime | 268.0 | 279.5 | 293.2 | 305.0 | 327.4 | 349.8 | 372.3 | 387.7 | 393.9 |

Blurul pilulei (doar al ei): `σ = min(10, |viteza| / 260)`. Viteza e în px/s și se ia din pozițiile de referință 668 · 709 · 758 · 800 · 880 · 960 · 1040 · 1095 · 1117 (aceiași timpi); formula e calibrată pe ele. Maximul e ≈ 9 px, în jurul lui 3.45 s.

**Umplerea albastră** e peste șină și sub pilulă, cu aceeași formă ca șina.
- Gradient liniar de la stânga la dreapta, cu `e = F − 4` (procente din lățime):
  - transparent (#2f326e α 0) la e%;
  - #2f3270 α 0.6 la (e+6)%;
  - #353a90 la (e+12)%;
  - #3b43b0 la (e+18)%;
  - #414bbd la (e+26)%;
  - #4652bf la 100%.
- Contur interior de 2 px, #7887ff α 0.12.
- Se desenează doar când F < 100. F (T):

| t | 3.37 | 3.4 | 3.433 | 3.467 | 3.5 | 3.533 | 3.567 | 3.6 | 3.667 | 3.733 | 3.9 | 4.1 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F (%) | 100 | 96.5 | 88.5 | 82 | 77.7 | 74.2 | 71.5 | 68.3 | 64.9 | 62.7 | 58.9 | 57.5 |

**Poziția pe ecran (centrul controlului).** Până la 3.2167 s scara e 1.0. După tăietură, controlul e **mărit de 2.107×** în jurul centrului său, deci are 2758 × 432 px. Un punct local (xl, yl) ajunge pe ecran la `X = cx + (xl − 654.5)·2.107`, `Y = cy + (yl − 102.5)·2.107`.

Urcarea, până la tăietură (T):

| t | cx | cy | t | cx | cy | t | cx | cy |
|---|---|---|---|---|---|---|---|---|
| 2.4 | 966 | 1290 | 2.7 | 950 | 863.5 | 3.0 | 873 | 649 |
| 2.45 | 965 | 1200 | 2.733 | 945.5 | 830 | 3.033 | 858.5 | 633.5 |
| 2.5 | 964 | 1112 | 2.767 | 941 | 800.5 | 3.067 | 843.5 | 619.5 |
| 2.533 | 963 | 1068 | 2.8 | 934 | 773.5 | 3.1 | 826.5 | 606.5 |
| 2.567 | 961 | 1029 | 2.833 | 926.5 | 748.5 | 3.133 | 810 | 595.5 |
| 2.6 | 958 | 984 | 2.867 | 917.5 | 724 | 3.167 | 790.5 | 585 |
| 2.633 | 956 | 943 | 2.9 | 908.5 | 703.5 | 3.2 | 772 | 576 |
| 2.667 | 953.5 | 902.5 | 2.933 | 897 | 683.5 | 3.2167 | 762 | 571.5 |
| | | | 2.967 | 885.5 | 664.5 | | | |

După tăietură, cu zoom 2.107 (T):

| t | cx | cy | t | cx | cy | t | cx | cy |
|---|---|---|---|---|---|---|---|---|
| 3.2167 | 690 | 626 | 3.633 | 153 | 570.5 | 4.067 | −104 | 570 |
| 3.233 | 670 | 619 | 3.667 | 121 | 571 | 4.1 | −131 | 569.5 |
| 3.267 | 616 | 605 | 3.7 | 94 | 571 | 4.133 | −162 | 569.5 |
| 3.3 | 566 | 593 | 3.733 | 69 | 571 | 4.167 | −196 | 568.5 |
| 3.333 | 526 | 584 | 3.767 | 47 | 571 | 4.2 | −240 | 568.5 |
| 3.367 | 491 | 577 | 3.8 | 29 | 570.5 | 4.233 | −284 | 568 |
| 3.4 | 445 | 571.5 | 3.833 | 16 | 570.5 | 4.267 | −340 | 568 |
| 3.433 | 398 | 569 | 3.867 | 4 | 570.5 | 4.3 | −408 | 567.5 |
| 3.467 | 353 | 567.5 | 3.9 | −9 | 570.5 | 4.333 | −498 | 566.5 |
| 3.5 | 308 | 568 | 3.933 | −23 | 570.5 | 4.367 | −626 | 565.5 |
| 3.533 | 265 | 568 | 3.967 | −38 | 570.5 | 4.4 | −772 | 564.5 |
| 3.567 | 224 | 568.5 | 4.0 | −57 | 570.5 | 4.433 | −939 | 563 |
| 3.6 | 186 | 569 | 4.033 | −79 | 570 | 4.467 | −1129 | 562 |

**Opacitatea controlului:** `1 − 0.85·ramp(4.17 → 4.46, easeIn) − 0.15·ramp(4.4 → 4.47)`.

**Blur direcțional:**
- vertical, pentru t < 2.8: `σ = min(16, |v_cy| × 0.0013)`;
- orizontal, pentru t > 4.1: `σ = min(12, |v_cx| × 0.0013)`.

**Orizontul albastru** e sub control.
- Elipsă de 3400 × 1500 (semiaxe 1700, 750), centrată pe x = 960. Marginea ei de sus e la `y = lerp(600, 760, ramp(2.55 → 3.22, easeInOut))`, deci se vede doar arcul de sus, la baza cadrului.
- Opriri: #1c47c9 α 0.55 la 0 → #173a9e α 0.45 la 0.55 → #12275f α 0.4 la 0.90 → α 0 la 1.0.
- Glow exterior: offset y −6, blur 80, extindere 20, #1a2f7a α 0.2.
- Lumină interioară la marginea de sus: offset y 12, blur 50, #6f8cff α 0.07.
- Opacitate `fade(2.42, 2.62, 3.0, 3.22, easeInOut)`.

### 4.3 S3: Dâre neon și „Opus” (vizibil 4.1 → 5.78 s)

**Traseele** (SVG, coordonate de ecran), pornind din dreapta-sus:
- **sus**: `M 2100 -150 C 1900 250 1700 420 1350 430 L -1400 462`. Lungime ≈ 3758 px. Puncte la distanța:
  - 500: (1815, 258);
  - 1000: (1358, 430);
  - 1500: (858, 436);
  - 2000: (358, 442);
  - 2350: (8, 446).
- **jos**: `M 2060 60 C 1780 420 1480 640 1150 664 L -1400 680`. Lungime ≈ 3675 px. Puncte la distanța:
  - 500: (1715, 420);
  - 1000: (1273, 646);
  - 1500: (775, 666);
  - 2000: (275, 669).

**Liniile.** Fiecare grup are două linii paralele:

| Grup | Linia | Offset (dx, dy) | Grosime w | Întârziere |
|---|---|---|---|---|
| sus | A | (0, 0) | 3 | 0 |
| sus | B | (0, +16) | 2.6 | 60 px |
| jos | A | (0, 0) | 3 | 0 |
| jos | B | (+10, +18) | 2.6 | 90 px |

**Ce parte se vede.** O linie arată bucata de traseu dintre distanța `coadă − întârziere` și `cap − întârziere` (limitată la [0, lungime]), cu capete rotunde.

**Cum se desenează.** Pe aceeași bucată se suprapun 4 trasări:
- #12d2dc, grosime 16w, α 0.07;
- #12d2dc, grosime 7w, α 0.16;
- #12d2dc, grosime 2.4w, α 0.55;
- #a9fffb, grosime w, α 1.

**Capul și coada** (K, liniar; distanțe în px de la începutul traseului):

| Grup | Capăt | Chei (t: distanță) |
|---|---|---|
| sus | cap | 4.12: 0 · 4.33: 1070 · 4.47: 1690 · 4.6: 2350 · 4.75: 3100 |
| sus | coadă | 4.35: 0 · 4.47: 440 · 4.6: 1090 · 4.73: 1690 · 4.87: 2500 |
| jos | cap | 4.3: 0 · 4.47: 950 · 4.6: 1480 · 4.73: 2020 · 4.87: 2600 · 5.0: 3100 |
| jos | coadă | 4.55: 0 · 4.73: 870 · 4.87: 1900 (easeOut) · 5.0: 2220 · 5.08: 2500 |

Dârele nu se mai desenează după 5.1 s.

**Cuvântul „Opus”**, până la tăietură.
- Roboto 83 px, #f4f4f5, glow alb α 0.12 cu blur 8.
- Caseta de text e centrată în (x, y), deci linia de bază e la y + 28.3, și e rotită cu r.
- Se desenează de la 4.35 s. Înainte de 4.367 s e la prima poziție, în afara cadrului.
- Traiectorie (T):

| t | x | y | r | t | x | y | r |
|---|---|---|---|---|---|---|---|
| 4.367 | 2032 | 75 | −48 | 4.9 | 1128 | 560 | 0 |
| 4.4 | 1975 | 138 | −48 | 4.933 | 1098 | 561 | 0 |
| 4.433 | 1918 | 201 | −48 | 4.967 | 1072 | 561 | 0 |
| 4.467 | 1861 | 264 | −47.6 | 5.0 | 1047 | 561 | 0 |
| 4.5 | 1804 | 327 | −44.9 | 5.033 | 1025 | 561 | 0 |
| 4.533 | 1742 | 385 | −39.7 | 5.067 | 1006 | 562 | 0 |
| 4.567 | 1672 | 434 | −31.3 | 5.1 | 988 | 562 | 0 |
| 4.6 | 1598 | 474 | −25 | 5.133 | 972 | 562 | 0 |
| 4.633 | 1527 | 503 | −19.9 | 5.167 | 958 | 562 | 0 |
| 4.667 | 1462 | 523 | −15.7 | 5.2 | 943 | 562 | 0 |
| 4.7 | 1398 | 539 | −11.9 | 5.233 | 929 | 562 | 0 |
| 4.733 | 1342 | 549 | −8.7 | 5.267 | 914 | 562 | 0 |
| 4.767 | 1291 | 556 | −5.8 | 5.3 | 894 | 562 | 0 |
| 4.8 | 1243 | 559 | −2.5 | 5.333 | 871 | 562 | 0 |
| 4.833 | 1199 | 560 | 0 | 5.367 | 833 | 562 | 0 |
| 4.867 | 1162 | 560 | 0 | 5.3833 | 805 | 562 | 0 |

**După tăietura de la 5.3833 s.**
- Aceeași poziționare ca înainte. Transformarea, în notație CSS: `translate(-50%, -50%) rotate(r) rotateY(ry) scale(s)`. rotateY se aplică în planul propriu al cuvântului, iar rotate(r) peste el, în planul ecranului.
- Perspectivă 900 px, centrată pe cuvânt.
- Glow-ul textului devine alb α 0.28 cu blur 18.
- Traiectorie (T):

| t | x | y | r | ry | s |
|---|---|---|---|---|---|
| 5.3833 | 1166 | 547 | 0 | 0 | 1.42 |
| 5.4 | 1161 | 547 | 0.2 | 0 | 1.42 |
| 5.433 | 1151 | 547 | 0.5 | 3 | 1.42 |
| 5.467 | 1134 | 547 | 1.1 | 11 | 1.42 |
| 5.5 | 1118 | 547 | 2.2 | 17 | 1.42 |
| 5.533 | 1102 | 537 | 3.9 | 23 | 1.42 |
| 5.567 | 1079 | 509 | 6.3 | 31 | 1.42 |
| 5.6 | 1053 | 462 | 9.9 | 40 | 1.4 |
| 5.633 | 1020 | 404 | 14.4 | 51 | 1.3 |
| 5.667 | 986 | 336 | 24 | 62 | 1.05 |
| 5.7 | 958 | 268 | 38 | 72 | 0.72 |
| 5.733 | 936 | 212 | 55 | 80 | 0.42 |
| 5.767 | 934 | 186 | 70 | 85 | 0.25 |

**Haloul** e sub cuvânt: elipsă de (660 × 300) × s, centrată pe cuvânt. Opriri: alb α 0.13 la 0 → α 0.05 la 0.636 → α 0 la 0.99. Opacitate `0.8 × fade(5.3833, 5.43, 5.62, 5.72)`.

**Strângerea.** `c = ramp(5.6 → 5.725, easeInOut)`.
- rotateY se înmulțește cu (1 − 0.7c); scara se înmulțește cu (1 + 0.5c).
- Spațierea dintre litere devine −0.4c em.
- Literele primesc un contur alb (#f4f4f5) de 14c px, care le îngroașă, iar tot cuvântul un blur σ = 2.5c.
- Fiecare literă se deplasează și se rotește separat, proporțional cu c:

| Literă | Deplasare verticală (em, × c) | Rotație (°, × c) |
|---|---|---|
| O | +0.019 | −39.5 |
| p | +0.145 | +30.0 |
| u | +0.125 | +13.0 |
| s | +0.097 | +27.9 |

- Opacitatea cuvântului: `1 − ramp(5.72 → 5.77)`.

**Lumina albastră** e sub dâre și sub cuvânt.
- Cerc cu raza 840, centru (xg, 545). Opriri: #2b4a78 α 0.95 la 0 → #1f3a60 α 0.85 la 0.424 → #1c3353 α 0.45 la 0.735 → α 0 la 1.018.
- Opacitate `fade(5.15, 5.32, 5.55, 5.74)`.
- xg (K):
  - înainte de tăietură: 5.15: 2250 → 5.3833: 1420;
  - după tăietură: 5.3833: 1190 · 5.47: 1030 · 5.53: 560 · 5.6: 260 · 5.74: −200.

### 4.4 S4: Bila și liniuța (vizibile 5.6 → 6.8 s)

**Liniuța.** Dreptunghi alb (#ffffff), centrat în (951.5, 609.5), gros de 9 px, cu capete rotunde, lățimea W.
- Glow: blur 10, alb α (0.55 + 0.4i); blur (24 + 40i), alb α (0.18 + 0.3i), unde `i = fade(6.37, 6.40, 6.42, 6.55)` e impactul.
- Se desenează când W > 0.5.
- W (T):

| t | 5.62 | 5.633 | 5.667 | 5.7 | 5.733 | 5.767 | 5.8 | 5.833 | 5.867 | 5.9 | 5.933 | 5.967 | 6.0 | 6.033 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| W | 0 | 5 | 49 | 97 | 131 | 155 | 175 | 191 | 203 | 211 | 219 | 225 | 231 | 233 |

| t | 6.067 | 6.133 | 6.45 | 6.467 | 6.5 | 6.533 | 6.567 | 6.6 | 6.633 | 6.667 | 6.7 | 6.733 | 6.76 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| W | 237 | 239 | 239 | 237 | 229 | 215 | 193 | 167 | 137 | 103 | 65 | 31 | 0 |

**Bila** se vede pentru 5.715 ≤ t < 6.39. Centrul și diametrul (T):

| t | x | y | Ø | t | x | y | Ø |
|---|---|---|---|---|---|---|---|
| 5.715 | 934 | 198 | 50 | 6.067 | 942.5 | 182.1 | 91 |
| 5.733 | 934 | 190 | 112 | 6.1 | 942.9 | 196 | 82 |
| 5.767 | 935 | 184 | 143 | 6.133 | 943.4 | 213 | 77 |
| 5.8 | 937 | 177.4 | 149 | 6.167 | 944 | 235.7 | 74 |
| 5.833 | 938 | 173.4 | 152 | 6.2 | 944.8 | 265.3 | 71 |
| 5.867 | 939.2 | 170.8 | 152 | 6.233 | 945.9 | 300.3 | 66 |
| 5.9 | 940.2 | 168.2 | 147 | 6.267 | 947.1 | 348.3 | 61 |
| 5.933 | 940.9 | 166.5 | 138 | 6.3 | 948.8 | 404.7 | 57 |
| 5.967 | 941.3 | 165.4 | 128 | 6.333 | 950.8 | 473.4 | 54 |
| 6.0 | 941.8 | 167.4 | 115 | 6.367 | 953 | 551.7 | 46 |
| 6.033 | 942.1 | 173.3 | 102 | 6.39 | 953.5 | 604 | 40 |

- **Culoarea**, cu `w = ramp(5.742 → 5.765)`:
  - până la 5.765: plină, `mix(#c9c9cc, #ffffff, w)`;
  - de la 5.765: gradient radial circular, cu centrul la 42% din lățime și 38% din înălțimea pătratului discului (puțin spre stânga-sus). Raza gradientului e distanța până la colțul cel mai îndepărtat al pătratului (≈ 0.85 × Ø). Gradientul e alb până la 62% din această rază și ajunge la #e9e9ee la 100%. Practic: o bilă albă cu o umbrire foarte fină în dreapta-jos.
- **Glow:** blur 14, alb α (0.1 + 0.45w). **Inel interior:** 2 px, #b4b4c8 α 0.35w.
- **Alungirea:** scaleX = 1/√a, scaleY = a, unde `a = 1 + 0.16·ramp(6.15 → 6.36)`.

**„Opus” mototolit**, peste disc.
- Roboto 83 px, spațiere −0.3 em, #fbfbfb, cu contur de 12 px de aceeași culoare și blur σ = 1.6.
- Centru: (x, y + 0.14·Ø), unde (x, y) și Ø sunt ale bilei în acel moment.
- Rotație `42° + (t − 5.72)·900°`.
- Scară uniformă `k = min(1, 0.7·max(Ø, 90) / 92.7)`, apoi vertical încă ×0.85.
- Opacitate `fade(5.715, 5.725, 5.745, 5.762)`.

**Haloul violet** e sub bilă.
- Cerc cu raza 330, centrat pe bilă. Opriri:
  - rgb(92, 92, 190) α 0.55 la 0;
  - rgb(52, 52, 120) α 0.42 la 0.311;
  - rgb(42, 42, 80) α 0.2 la 0.636;
  - α 0 la 0.99.
- Opacitate `fade(5.73, 5.80, 5.98, 6.22)`.

**Arcurile de viteză** se văd între 5.64 și 6.04.

| # | Traseu (la deplasare 0) | w | Gradient pe y |
|---|---|---|---|
| 1 | `M 568 -20 C 538 250 556 520 662 775` | 3.2 | −20 → 775 |
| 2 | `M 612 70 C 590 300 606 540 690 720` | 2.6 | 70 → 720 |
| 3 | `M 1196 120 C 1180 420 1250 700 1392 1010` | 3.2 | 120 → 1010 |
| 4 | `M 1246 230 C 1236 470 1290 690 1390 880` | 2.6 | 230 → 880 |

- Culoarea e #2ef2f0, cu un gradient vertical de opacitate care se mișcă odată cu arcul: 0 la capătul de sus, 1 la 30%, 1 la 72%, 0 la capătul de jos.
- Fiecare arc are 4 trasări cu capete rotunde: grosime 18w α 0.07; 7w α 0.18; 2.2w α 0.6; w α 1.
- Toate arcurile se deplasează vertical cu dy (K):

| t | 5.64 | 5.667 | 5.7 | 5.733 | 5.767 | 5.8 | 5.833 | 5.867 | 5.9 | 5.933 | 5.967 | 6.0 | 6.04 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| dy | 1180 | 941 | 700 | 330 | 150 | 0 | −200 | −380 | −520 | −630 | −720 | −800 | −880 |

### 4.5 S5: „Fable” și „Sonnet” (vizibile 6.4 → 8.25 s)

**„Fable”: cuvântul întreg.**
- Roboto 106 px, centrat orizontal pe x = 925.
- Linia de bază e la `yi + 28.6`, unde yi e centrul vizual al literelor (T):

| t | 6.43 | 6.533 | 6.567 | 6.6 | 6.633 | 6.667 | 6.7 | 6.733 | 6.767 | 6.8 |
|---|---|---|---|---|---|---|---|---|---|---|
| yi | 575 | 412 | 381 | 365 | 371 | 392 | 432 | 491 | 536 | 556 |

| t | 6.833 | 6.867 | 6.9 | 6.933 | 6.967 | 7.0 | 7.033 | 7.067 | 7.1 | 7.2 |
|---|---|---|---|---|---|---|---|---|---|---|
| yi | 563 | 561 | 556 | 545 | 515 | 484 | 470 | 460 | 452 | 440 |

- **Scara cuvântului:** orizontal `sp·S`, vertical `S`, față de punctul aflat la 50% din lățime și 70% din înălțime.
  - `S = lerp(0.55, 1, ramp(6.43 → 6.56, easeOut))`.
  - sp (T): 6.43: 0.16 · 6.5: 0.45 · 6.533: 0.75 · 6.567: 0.83 · 6.6: 0.91 · 6.633: 0.94 · 6.7: 0.96 · 6.733: 0.98 · 6.8: 1.
- **Opacitatea** (K): 6.42: 0 · 6.46: 1 · 6.95: 1 · 7.0: 0.8 · 7.067: 0.42 · 7.13: 0.
- **Luminozitatea:** `1 − 0.45·ramp(6.97 → 7.08)`.

**„Fable”: fiecare literă.** i = 0…4 pentru F, a, b, l, e, cu `u = i/4`.
- `tangle = 1 − ramp(6.43 → 6.66, easeOut)`, iar `arc = fade(6.5, 6.57, 6.62, 6.7)`.
- `rot = r1·170·tangle + (u − 0.5)·70·arc + r2·40·arc`
- `ridicare = −sin(πu)·40·arc + r1·22·arc`
- `jx = r2·46·tangle`, iar `jy = r1·34·tangle`.
- `settle = 6.8 + 0.1·sin(πu)`; `b = clamp((t − 6.6)/(settle − 6.6), 0, 1)`; activ doar cât t < settle.
- `amp = 62·sin(πb)` cât e activ, altfel 0.
- `val = dir·amp·(0.55 + 0.45·sin(πu))`, iar `balans = dir·9·sin(πb)` cât e activ.
- **Transformarea literei:** `translate(jx, jy + val + ridicare)`, apoi `rotate(rot + balans)`.
- **Culoarea:** `cy = 1 − ramp(6.47 → 6.53)`.
  - Culoarea e `mix(#f4f4f5, #2ef2f0, cy)`.
  - Cât cy > 0.5, litera e **doar contur**, fără umplere.
  - Conturul are grosimea 2.5·cy px.
  - Glow: blur 16, #2ef2f0 α 0.6 cât cy > 0; după aceea alb α 0.18.

| Literă | u | r1 | r2 | dir | settle (s) |
|---|---|---|---|---|---|
| F | 0 | −0.395 | +0.150 | +1 (în jos) | 6.800 |
| a | 0.25 | +0.300 | −0.294 | −1 (în sus) | 6.871 |
| b | 0.5 | +0.130 | +0.436 | +1 | 6.900 |
| l | 0.75 | +0.279 | −0.379 | −1 | 6.871 |
| e | 1 | +0.062 | +0.330 | +1 | 6.800 |

**„Sonnet”** se desenează de la 6.95 s.
- Roboto 104 px, centrat orizontal pe x, cu linia de bază la y + 37.4.
- Culoarea: `mix(#5b5a66, #f4f4f5, L)`; opacitatea: `0.3 + 0.7·L`, unde `L = ramp(6.95 → 7.07)`.
- Glow alb α 0.18 cu blur 20.
- Sub text: o elipsă 840 × 340 centrată în (x, y), cu opririle alb α 0.045 la 0 → α 0.02 la 0.636 → α 0 la 0.99.
- Blur vertical de la 7.7 s: `σ = min(14, |v_y| × 0.0013)`.
- x (T): până la 7.0: 925 · 7.9: 924 · 7.933: 919 · 7.967: 912.4 · 8.0: 911.3 · 8.067: 912 · 8.1: 914 · 8.133: 920.
- y (T):

| t | y | t | y | t | y | t | y |
|---|---|---|---|---|---|---|---|
| 6.95 | 650 | 7.267 | 545.8 | 7.567 | 515 | 7.867 | 402.7 |
| 7.0 | 612 | 7.3 | 543.7 | 7.6 | 508 | 7.9 | 379.7 |
| 7.033 | 590 | 7.333 | 541.7 | 7.633 | 500 | 7.933 | 355.8 |
| 7.067 | 578.5 | 7.367 | 539.5 | 7.667 | 490.4 | 7.967 | 326.1 |
| 7.1 | 569 | 7.4 | 537.2 | 7.7 | 479.7 | 8.0 | 294.2 |
| 7.133 | 562 | 7.433 | 534.5 | 7.733 | 467.7 | 8.033 | 253.2 |
| 7.167 | 556 | 7.467 | 531 | 7.767 | 453.6 | 8.067 | 208.5 |
| 7.2 | 551.6 | 7.5 | 526 | 7.8 | 438.5 | 8.1 | 149.5 |
| 7.233 | 548.6 | 7.533 | 521 | 7.833 | 420.8 | 8.133 | 76 |
| | | | | | | 8.167 | −10 |
| | | | | | | 8.2 | −110 |

**Luminile din S5**, sub cuvinte:
- **Albă:** elipsă 520 × 400, centru (960, yi). Opriri: alb α 0.12 la 0 → α 0.05 la 0.636 → α 0 la 0.99. Opacitate `0.9·fade(6.44, 6.52, 6.8, 6.92)`.
- **Indigo:** elipsă 1560 × 880, centru (930, yb). Opriri:
  - rgb(62, 66, 185) α 0.78 la 0;
  - rgb(48, 50, 140) α 0.6 la 0.453;
  - rgb(34, 34, 86) α 0.28 la 0.792;
  - α 0 la 1.018.

  Opacitatea (K): 6.76: 0 · 6.87: 0.45 · 6.95: 0.75 · 7.02: 1 · 7.12: 0.9 · 7.25: 0.45 · 7.38: 0. yb (K): 6.76: 640 · 6.87: 620 · 7.02: 540 · 7.12: 430 · 7.3: 330.

### 4.6 S6: Butonul like și „TRY CLAUDE” (vizibile 8.11 → 11.7 s)

**Butonul** e centrat în (X, Y) și nu are disc de fundal.
- **Iconița:** „thumbs up” (Anexa A), 124 px. Centrul ei e la (X − 2, Y − 2). Culoarea: `mix(#ffffff, #cdd0ff, nuanță)`.
- **Inelul:** cerc cu raza 118 (centrul liniei), desenat în trei straturi:
  - linia principală: de la raza 116.5 la 119.5 (3 px), cu margini moi de 0.8 px;
  - margine exterioară slabă: de la 120.5 la 124, opacitate 0.25;
  - glow, doar când g > 0: de la 113 la 123, blurat cu σ = 7, opacitate 0.6·g.
- **Deschiderile inelului:** inelul e deschis la orele 3 și 9. Opacitatea lui depinde de unghi (0° = sus, sens orar). În jurul lui 90° și 270°:

  | Distanța față de 90° sau 270° | ≥ 32° | 20° | 15° | 10° | ≤ 5° |
  |---|---|---|---|---|---|
  | Opacitate | 1 | 0.7 | 0.35 | 0.1 | 0 |

  Între valori, opacitatea se interpolează liniar.
- **Apariția inelului:** opacitate C și scară `0.72 + 0.28·C`, unde `C = ramp(8.27 → 8.37, easeOut)`. Iconița e vizibilă tot timpul.
- **Culoarea inelului:** `mix(mix(rgb(v, v, v+3), #77d0fa, g), #b6bbdb, 0.6·nuanță)`.
  - v (K): 8.37: 83 · 8.533: 110 · 8.867: 160 · 8.933: 176 · 9.333: 214 · 10.0: 196 · 11.0: 204.
  - g (K): 8.5: 0 · 8.6: 0.75 · 8.667: 1 · 8.733: 0.75 · 8.8: 0.45 · 8.867: 0.
- **Lumina din spatele butonului:** cerc cu raza 215, centrat la 45 px **sub** centrul butonului. Culoarea e #bed7f0, cu α 0.36 la 0 · 0.31 la 0.3 · 0.23 la 0.5 · 0.13 la 0.7 · 0.03 la 0.9 · 0 la 1.0. Opacitatea (K): 8.5: 0 · 8.533: 0.12 · 8.6: 0.6 · 8.667: 1 · 8.733: 0.6 · 8.8: 0.27 · 8.867: 0.
- **Nuanța lavandă:** `nuanță = clamp(1 − |xL − X| / 170, 0, 1) · fade(9.3, 9.6, 10.3, 10.5)`, unde xL e poziția luminilor indigo (mai jos).

**Poziția butonului și a etichetei** (T). X e deja calculat pentru lățimea lui „TRY CLAUDE”.

| t | X | Y | centru etichetă | t | X | Y | centru etichetă |
|---|---|---|---|---|---|---|---|
| 8.14 | 935.5 | 1190 | — | 9.4 | 899.5 | 508.7 | 1398.6 |
| 8.167 | 935.5 | 990 | — | 9.467 | 885.8 | 508.5 | 1384.9 |
| 8.2 | 935.5 | 915 | — | 9.533 | 863.5 | 508.5 | 1362.6 |
| 8.233 | 935.5 | 860 | — | 9.6 | 831.6 | 508.6 | 1330.8 |
| 8.267 | 935.5 | 817 | — | 9.667 | 774.4 | 508.6 | 1273.6 |
| 8.3 | 935.5 | 779 | — | 9.733 | 715.7 | 508.6 | 1214.9 |
| 8.333 | 935.5 | 747 | — | 9.8 | 680.3 | 508.6 | 1179.5 |
| 8.4 | 935.5 | 696.5 | — | 9.867 | 658.5 | 508.5 | 1157.8 |
| 8.467 | 935.5 | 656 | — | 9.933 | 643.2 | 508.5 | 1142.6 |
| 8.533 | 935.5 | 624 | — | 10.0 | 632.5 | 508.6 | 1132.0 |
| 8.6 | 935.5 | 599 | — | 10.067 | 625.1 | 508.6 | 1124.7 |
| 8.667 | 935.5 | 580 | — | 10.133 | 618.7 | 508.6 | 1118.3 |
| 8.733 | 935.2 | 559 | — | 10.2 | 614.3 | 508.5 | 1114.0 |
| 8.8 | 935.2 | 544 | — | 10.267 | 610.8 | 508.5 | 1110.8 |
| 8.867 | 935.0 | 532 | — | 10.333 | 608.6 | 508.4 | 1108.7 |
| 8.933 | 934.3 | 524 | — | 10.4 | 607.1 | 508.4 | 1107.3 |
| 9.0 | 932.8 | 517.5 | 1431.7 | 10.5 | 605.9 | 508.3 | 1106.5 |
| 9.067 | 931.0 | 513 | 1429.9 | 10.6 | 604.9 | 508.2 | 1106.1 |
| 9.133 | 927.9 | 510 | 1426.8 | 11.0 | 603.3 | 508.2 | 1107.2 |
| 9.2 | 923.5 | 509 | 1422.5 | 11.7 | 600.6 | 508.2 | 1108.0 |
| 9.267 | 917.1 | 508.8 | 1416.2 | | | | |
| 9.333 | 909.4 | 508.7 | 1408.5 | | | | |

**„TRY CLAUDE”**
- Roboto 81 px, lățime ≈ 466 px, centrat pe x la „centru etichetă” și vertical pe y = 517 (linia de bază la 544.7).
- Culoarea: `mix(#1f1e23, #f4f4f5, E)`, unde E (K): 9.06: 0 · 9.2: 0.35 · 9.33: 0.62 · 9.5: 1.
- Nu se desenează înainte de 9.06 s.

**Blur direcțional** pe tot stratul S6 (buton, etichetă, iconițele albastre):
- orizontal: `σ = min(10, |v_X| × 0.0013)`;
- vertical, doar pentru t < 8.5: `σ = min(14, |v_Y| × 0.0013)`.

**Fundalul exploziei** acoperă tot ecranul, cu opacitatea `fade(8.55, 8.66, 8.98, 9.16)`. De jos în sus:
1. #1a1e29, opac;
2. în colțul **stânga-sus**, gradient eliptic centrat în (0, 0), cu semiaxele (768, 486): rgb(20, 64, 200) α 0.75 la 0 → rgb(20, 50, 150) α 0.35 la 0.45 → α 0 la 1.0;
3. în colțul **dreapta-jos**, gradient eliptic centrat în (1920, 1080), cu semiaxele (691.2, 432): rgb(22, 58, 170) α 0.65 la 0 → rgb(20, 45, 130) α 0.3 la 0.45 → α 0 la 1.0.

**Cele șase iconițe albastre** se văd între 8.6 și 9.2 s.
- „Thumbs up” de 92 px, #4897e5, rotite −6°.
- Pozițiile la 8.667 s: (394, 332), (1555, 311), (349, 719), (1603, 668), (668, 895), (1310, 902).
- Toate urcă cu 250 px/s: `y = y₀ − (t − 8.667)·250`.
- Scara (K): 8.6: 0 · 8.645: 1.12 (easeOut) · 8.7: 1 (easeInOut).
- Opacitatea: `1 − ramp(8.99 → 9.17)`.

**Luminile indigo („clepsidra”)** sunt sub buton.
- Două cercuri cu raza 380, centrate în (xL, 257) și (xL, 787), adică deasupra și sub etichetă.
- Opriri: rgb(44, 46, 140) α 0.55 la 0 → rgb(36, 38, 110) α 0.4 la 0.396 → rgb(30, 30, 80) α 0.16 la 0.735 → α 0 la 0.99.
- Opacitate `fade(9.28, 9.55, 10.25, 10.55)`.
- xL (T):

| t | 9.25 | 9.3 | 9.4 | 9.5 | 9.6 | 9.7 | 9.8 | 9.9 | 10.0 | 10.1 | 10.2 | 10.3 | 10.4 | 10.55 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| xL | 1620 | 1560 | 1512 | 1432 | 1360 | 1284 | 1148 | 992 | 800 | 644 | 528 | 432 | 400 | 380 |

### 4.7 S7: Semnătura „Anthropic” (de la 11.7 s)

**Fundal și cuvânt**
- Fundalul e negru opac, #000000.
- Cuvântul e Inter 400, 66 px, centrat pe x = 961.5, cu linia de bază la y = 599.
- Fiecare literă e un strat separat, fără kerning între litere. Centrele lor:

| Literă | A | n | t | h | r | o | p | i | c |
|---|---|---|---|---|---|---|---|---|---|
| Centru x | 833.0 | 875.2 | 905.5 | 935.8 | 967.8 | 1000.0 | 1038.9 | 1067.1 | 1093.9 |

**Transformarea literelor**
- Perspectivă de 600 px. Punctul de fugă e centrul cuvântului, (961.5, 574.6).
- Transformarea, în notație CSS: `translate(dx, dy) scale(s) rotateX(rx) rotateY(ry) rotateZ(rz)`. Prima e cea mai exterioară: litera se rotește întâi în jurul lui Z, apoi Y, apoi X, apoi e scalată și deplasată.
- Punctul de pivot al fiecărei litere e la 50% din lățimea ei și la 62% din înălțimea rândului. Rândul are 79.2 px (line-height 1.2) și începe la y = 535.

**Culoarea unei litere**
```
bază  = mix(#f4f4f5, #ff9396, roz)
lit   = mix(#4a2324, bază, luminozitate)
final = mix(lit, #f4f4f5, alb)
```

**„A”**, prima literă, se vede de la 11.7 s. Toate cheile sunt K (liniar); roz = 1.

| Parametru | Chei (t: valoare) |
|---|---|
| dx | 11.68: −300 · 11.7: −128 · 11.733: −70 · 11.767: 39 · 11.8: 59 · 11.833: 59 · 11.867: 29 · 11.9: −16 · 11.933: −47 · 11.967: −60 · 12.0: −59 · 12.033: −49 · 12.067: −34 · 12.1: −19 · 12.133: −11 · 12.167: −3 · 12.25: 0 |
| s | 11.7: 4.2 · 11.733: 3.2 · 11.767: 1.9 · 11.8: 2.1 · 11.833: 2.4 · 11.867: 2.55 · 11.9: 2.27 · 11.933: 2.0 · 11.967: 1.75 · 12.0: 1.5 · 12.033: 1.31 · 12.067: 1.22 · 12.1: 1.12 · 12.133: 1.06 · 12.167: 1.02 · 12.2: 1.0 |
| rotateY | 11.7: 86 · 11.733: 80 · 11.767: 66 · 11.8: 64 · 11.833: 54 · 11.867: 26 · 11.9: 0 |
| luminozitate | 11.7: 0.75 · 11.733: 0.8 · 11.767: 0.77 · 11.8: 0.9 · 11.833: 0.97 · 11.867: 1 |

**„c”**, ultima literă, se vede de la 11.755 s. Toate cheile sunt K (liniar).

| Parametru | Chei (t: valoare) |
|---|---|
| dx | 11.74: 150 · 11.767: 109 · 11.8: 66 · 11.833: 30 · 11.867: 33 · 11.9: 49 · 11.933: 60 · 11.967: 58 · 12.0: 40 · 12.033: 14.5 · 12.067: −6 · 12.1: −21.5 · 12.133: −29.5 · 12.167: −29.5 · 12.2: −24 · 12.233: −16 · 12.267: −6.5 · 12.3: −2 · 12.35: 0 |
| dy | 11.767: −13 · 11.8: −16 · 11.833: −7 · 11.9: 0 |
| s | 11.767: 2.1 · 11.8: 1.65 · 11.833: 1.3 · 11.867: 1.24 · 11.9: 1.35 · 11.933: 1.5 · 11.967: 1.65 · 12.0: 1.68 · 12.033: 1.58 · 12.067: 1.47 · 12.1: 1.42 · 12.133: 1.34 · 12.167: 1.26 · 12.2: 1.18 · 12.233: 1.1 · 12.267: 1.05 · 12.3: 1.02 · 12.35: 1.0 |
| rotateY | 11.767: 40 · 11.8: 20 · 11.833: 45 · 11.867: 62 · 11.9: 62 · 11.933: 50 · 11.967: 30 · 12.0: 0 |
| rotateZ | 11.767: 28 · 11.8: 20 · 11.833: 8 · 11.867: 0 |
| luminozitate | 11.767: 0.47 · 11.8: 0.62 · 11.833: 0.9 · 11.867: 1 |
| roz | 11.95: 0 · 12.0: 0.1 · 12.067: 0.35 · 12.1: 0.5 · 12.167: 0.6 · 12.267: 0.62 · 12.4: 0.8 · 12.6: 1 |

**Literele din mijloc** (n, t, h, r, o, p, i) cad de sus. Parametrii fiecăreia:

| Literă | Start (s) | Înălțime H (px) | Balans stânga Ls (px) | Din dreapta Rd (px) | Scară maximă Sm |
|---|---|---|---|---|---|
| n | 11.880 | 195 | 48 | 0 | 2.40 |
| t | 11.965 | 193.5 | 44 | 0 | 2.085 |
| h | 12.050 | 192 | 40 | 0 | 1.77 |
| r | 12.160 | 136 | 24 | 0 | 1.595 |
| o | 12.271 | 80 | 8 | 0 | 1.42 |
| p | 12.385 | 67.5 | 4 | 30 | 1.36 |
| i | 12.500 | 55 | 0 | 60 | 1.30 |

Curbele sunt aceleași pentru toate. `τ = t − start`; toate sunt K (liniar):

| Curbă | Chei (τ: valoare) | Unde se folosește |
|---|---|---|
| D | −0.01: 1.35 · 0.02: 1 · 0.053: 0.42 · 0.087: 0.05 · 0.12: 0 | dy = −H·D |
| B | 0.02: −0.5 · 0.053: 0.25 · 0.087: 0.85 · 0.12: 1 · 0.153: 0.9 · 0.22: 0.55 · 0.29: 0.15 · 0.36: 0 | dx = −Ls·B + Rd·R |
| R | 0.02: 1 · 0.055: 0.38 · 0.088: 0.3 · 0.12: 0.13 · 0.155: 0.02 · 0.2: 0 | (în dx) |
| G | 0.02: 1 · 0.053: 1 · 0.087: 0.62 · 0.12: 0.45 · 0.153: 0.33 · 0.22: 0.14 · 0.3: 0 | s = 1 + (Sm − 1)·G |
| rotateX | 0: 35 · 0.05: 10 · 0.1: 0 | |
| rotateZ | 0: −75 · 0.05: −25 · 0.1: 0 | |
| luminozitate | 0: 0.45 · 0.04: 0.85 · 0.08: 1 | |

Roz = 1. Litera se vede de la τ ≥ −0.005.

**Trecerea de la roz la alb.** Parametrul „alb” din formula culorii are 6 curbe măsurate (T), notate W0…W5:

| Curbă | Chei (t: valoare) |
|---|---|
| W0 | 12.8: 0 · 13.0: 0.3 · 13.333: 0.68 · 13.5: 0.84 · 13.667: 0.94 · 14.1: 1 |
| W1 | 12.9: 0 · 13.0: 0.12 · 13.333: 0.4 · 13.5: 0.6 · 13.667: 0.76 · 14.1: 0.88 |
| W2 | 12.95: 0 · 13.333: 0.19 · 13.5: 0.35 · 13.667: 0.55 · 14.1: 0.73 |
| W3 | 13.333: 0 · 13.5: 0.1 · 13.667: 0.24 · 14.1: 0.43 |
| W4 | 13.45: 0 · 13.667: 0.08 · 14.1: 0.18 |
| W5 | 13.5: 0 · 13.667: 0.06 · 14.1: 0.16 |

Litera cu indexul i (0…8) folosește `p = i/8 × 5`. Valoarea ei e un amestec liniar între `W⌊p⌋` și `W⌊p⌋+1`, cu ponderea `p − ⌊p⌋`. Rezultatul, în procente de alb:

| timp (s) | A | n | t | h | r | o | p | i | c |
|---|---|---|---|---|---|---|---|---|---|
| 13.0 | 30 | 19 | 10 | 4 | 1 | 0 | 0 | 0 | 0 |
| 13.333 | 68 | 51 | 35 | 22 | 10 | 0 | 0 | 0 | 0 |
| 13.5 | 84 | 69 | 54 | 38 | 22 | 9 | 4 | 1 | 0 |
| 13.667 | 94 | 83 | 71 | 58 | 40 | 22 | 12 | 7 | 6 |
| 14.1 → final | 100 | 93 | 84 | 75 | 58 | 40 | 24 | 17 | 16 |

---

## 5. Coloana sonoră

### 5.1 Parametri

- **Format:** 150 BPM (half-time), **La minor**, 48 kHz, stereo, 16 bit.
- **Grila:** primul downbeat e la **0.11 s**, un timp (beat) durează 0.4 s, o măsură 1.6 s.
  - `beat(n) = 0.11 + 0.4·n`.
  - Măsurile încep la 0.11, 1.71, 3.31, 4.91, 6.51, 8.11, 9.71 și 11.31 s.
- **Loudness:** normalizat la RMS 0.2 (≈ −14 dBFS), fără a depăși vârful de −1 dBFS.
- **Capete:** fade-in de 10 ms la început, fade-out de 0.45 s la final.
- **Master:** reverb tip Freeverb (8 comb-uri, feedback 0.86, damping 0.3; 4 allpass-uri), soft-clip `tanh(1.1x)/1.1`.
- **Sidechain:** fiecare kick coboară pad-ul și basul la 35%. Revin după curba (n/N)^0.7 în 0.28 s, cu release de 0.12 s.

### 5.2 Armonia (pad)

- **Sunetul:** 3 oscilatoare saw pe fiecare notă (−8, 0, +8 cenți), întinse în stereo de la stânga la dreapta după ordinea notelor.
- **Filtrul:** trece-jos, rezonanță 0.8. Cutoff-ul urcă de la 700 la 2000 Hz în 0.8 s și are un LFO de 0.3 Hz (±20%).
- **Anvelopa:** atac 0.45 s, release 0.35 s după sfârșitul acordului. Pad-ul pornește cu 0.05 s înainte de beat. Trimis 50% în reverb.

| Start (s) | Beat | Durată | Bas | Note pad | Acord |
|---|---|---|---|---|---|
| 0.11 | 0 | 1 măsură | A1 | A3 C4 E4 G4 B4 (volum 0.8) | Am9 |
| 1.71 | 4 | 1 măsură | F1 | F3 A3 C4 E4 | Fmaj7 |
| 3.31 | 8 | 1 măsură | C2 | E3 G3 B3 D4 | Cmaj9 |
| 4.91 | 12 | 1 măsură | E1 | G3 B3 D4 F#4 | Em9 |
| 6.51 | 16 | 1 măsură | A1 | G3 B3 C4 E4 | Am9 |
| 8.11 | 20 | 1 măsură | F1 | A3 C4 E4 G4 | Fmaj9 |
| 9.71 | 24 | 1 măsură | D2 | F3 A3 C4 E4 | Dm9 |
| 11.31 | 28 | 1 timp | E1 | E3 A3 B3 D4 | E7sus4 |
| 11.71 | 29 | până la final | A1 | A3 B3 C4 E4 A4 (cutoff ×1.2) | Am(add9) |

### 5.3 Bas (sub)

- **Sunetul:** sinus trecut prin `tanh(1.4x)`, atac 6 ms, release 30 ms.
- **Note lungi:** A1 ține de la 0.11 la 3.26 s (volum 0.36). F1 cântă **peste el** de la 1.71 la 3.26 s (volum 0.4).
- **Lovituri 808**, din măsura 2 (3.31 s) până la 11.31 s: pe fiecare kick, cu tonica acordului măsurii.
  - Tonicile, pe măsuri: C2, E1, A1, F1, D2.
  - Durata: 0.44 s; 0.48 s pe a 11-a șaisprezecime.
  - Pe downbeat, nota alunecă în ~50 ms de la o cvintă mai sus (×1.5) la tonică.

### 5.4 Tobe (1.71 → 11.31 s)

- **Kick:** sinus cu pitch 44 Hz + 120 Hz·e^(−t/0.032), decay 0.3 s, un click de zgomot de 3.5 ms, saturat cu tanh.
  - Măsura 1: doar pe downbeat, la 1.71.
  - Măsurile 2–6: pe șaisprezecimile 0, 6 și 10 (+0, +0.6, +1.0 s). Timpii: 3.31, 3.91, 4.31 · 4.91, 5.51, 5.91 · 6.51, 7.11, 7.51 · 8.11, 8.71, 9.11 · 9.71, 10.31, 10.71.
- **Clap:** pe șaisprezecimea 8 (backbeat în half-time), la 4.11, 5.71, 7.31, 8.91 și 10.51 s.
  - 3 impulsuri de zgomot (la 0, 11 și 23 ms) și o coadă e^(−t/0.11).
  - Band-pass la 1250 Hz (stânga) și 1350 Hz (dreapta).
- **Hi-hat închis:** zgomot high-pass 8.2 kHz, decay 32 ms, pe fiecare șaisprezecime (la 0.1 s).
  - Accente în ciclu: 1, 0.35, 0.65, 0.35.
  - Volum 0.45 în măsura 1 și 0.75 în măsurile 2–6.
  - Panoramă alternativă: +0.25 / −0.1.
  - În măsurile 3 și 5 (4.91–6.51 și 8.11–9.71), după fiecare a patra șaisprezecime, încă un hat la +0.05 s.
- **Rafală de hat:** 8 hat-uri la 10.51 + k·0.05 s (k = 0…7), cu volum crescător 0.25 → 0.6.

### 5.5 Clopoței (FM)

- **Sunetul:** purtătoare f, modulator 3.5f cu index 2.2, care scade cu e^(−t/0.25). Plus un parțial la 2.01f (30%). Decay implicit 1.3 s, 70% în reverb.
- **Notele** (t s: notă, volum, panoramă):
  - 0.13: E5, 0.8, +0.3;
  - 0.91: B5, 0.5, −0.3;
  - 1.71: C6, 0.55, +0.35;
  - 2.51: A5, 0.5, −0.25;
  - 3.55: E6, 0.6, +0.2;
  - 4.91: B5, 0.45, −0.35;
  - 6.61: G5, 0.5, +0.3;
  - 8.63: E6, 0.45, 0;
  - 9.71: A5, 0.45, −0.3;
  - 12.91: C6, 0.5, +0.25 (decay 1.6);
  - 13.31: B5, 0.42, −0.25 (decay 1.6);
  - 13.71: A5, 0.4, 0 (decay 2.0).

### 5.6 Efecte sonore, sincronizate cu imaginea

**Rețetele sunetelor**

| Sunet | Rețetă |
|---|---|
| whoosh | Zgomot printr-un band-pass (Q 1.6) care alunecă exponențial de la f₀ la f₁. Anvelopa urcă pătratic până la vârf, apoi coboară cu puterea 1.6. Panorama alunecă liniar. |
| click | Sinus cu decay de 6 ms, plus zgomot de 1.5 ms. Durează 50 ms. |
| pop | Sinus care coboară de la 2.2f la f în 18 ms, cu decay de 70 ms. |
| sparkle | Ping-uri sinus aleatorii între 2.4 și 6.6 kHz, cu decay de 30 ms și panoramă aleatorie ±0.8. |
| impact | Boom sinus de 38 Hz (+60 Hz la atac), plus un crack de zgomot trece-jos (3.9 → 0.9 kHz), saturat. |
| zap | Două saw-uri decalate cu 1.2%, cu pitch care alunecă, printr-un band-pass la 2.5 × pitch (Q 2.5). |
| whistle | Sinus care alunecă pe o curbă pătratică. |
| pluck | Saw printr-un trece-jos 5.5 kHz → 300 Hz (e^(−t/0.07)), cu amplitudinea e^(−t/0.28). |
| riser | Zgomot band-pass 400 → 8000 Hz, plus sinus 110 → 880 Hz, cu anvelopa p^2.2. |
| crash | Zgomot high-pass 6.5 kHz, cu decay de 0.7 s. |

**Lista de efecte**

| t (s) | Efect | Parametri |
|---|---|---|
| 0.00 | whoosh | 0.42 s, 5200 → 380 Hz, volum 0.9, pan +0.3 → −0.2, vârf la 25% |
| 0.10 | whoosh | 0.30 s, 1800 → 5200 Hz, 0.45, pan +0.7 → −0.7, vârf la 40% (capsula) |
| 0.12 | sparkle | 0.26 s, 70 ping-uri/s, 0.9 |
| 0.64 · 0.67 · 0.70 · 0.73 · 0.77 | click | 1500 / 1460 / 1420 / 1380 / 1340 Hz, 0.55, pan −0.2 (backspace) |
| 0.83 · 0.87 · 0.90 · 0.93 · 0.97 · 1.00 · 1.03 · 1.07 | click | ciclu 2300 / 2480 / 2660 Hz, 0.5, pan +0.2 (tastare) |
| 1.10 | click | 3100 Hz, 0.35, pan +0.3 |
| 1.52 | whoosh | 0.2 s, 900 → 2600 Hz, 0.25 |
| 1.54 | pop | 520 Hz, 0.6 (meniul) |
| 1.97 / 2.03 | click | 2600 Hz 0.5 / 2900 Hz 0.55 (selecție) |
| 2.04 | sparkle | 0.25 s, 40/s, 0.8 |
| 2.10 | impact | 0.22, coadă 0.4 (kick-ul de cameră) |
| 2.40 | whoosh | 0.42 s, 300 → 3200 Hz, 1.0, pan −0.3 → +0.3, vârf la 55% (whip) |
| 2.55 | whoosh | 0.35 s, 2400 → 500 Hz, 0.45, pan +0.2 → −0.2, vârf la 30% |
| 3.215 | impact | 0.35, coadă 0.6 (tăietura) |
| 3.22 | click | 1700 Hz, 0.5 |
| 3.33 | whoosh | 0.26 s, 700 → 4200 Hz, 0.55, pan −0.4 → +0.6, vârf la 60% (pilula) |
| 3.40 · 3.45 · 3.50 | pluck | E5, G5, B5, 0.5, pan −0.2 / +0.05 / +0.3 |
| 4.08 | whoosh | 0.38 s, 3000 → 500 Hz, 0.8, pan +0.5 → −0.9, vârf la 70% (ieșirea controlului) |
| 4.20 | zap | 0.62 s, 1800 → 520 Hz, 1.0, pan +0.9 → −0.9 (neon) |
| 4.33 | zap | 0.55 s, 1400 → 380 Hz, 0.7, pan +0.9 → −0.9 |
| 4.35 | sparkle | 0.5 s, 30/s, 0.7 |
| 5.22 | whoosh | 0.2 s, 800 → 3800 Hz, 0.6, pan +0.4 → −0.4, vârf la 85% |
| 5.383 | impact | 0.28, coadă 0.5 (tăietura) |
| 5.50 | whoosh | 0.26 s, 600 → 3200 Hz, 0.55, pan −0.2 → +0.2, vârf la 75% |
| 5.63 | whoosh | 0.4 s, 900 → 5200 Hz, 0.55, pan −0.6 → +0.6, vârf la 35% (arcurile) |
| 5.735 | pop | 420 Hz, 0.8 (bila) |
| 6.00 | whistle | 0.4 s, 1500 → 260 Hz, 1.0 (căderea) |
| 6.39 | impact + clap | impact 0.55, coadă 0.7; clap 0.6 |
| 6.42 | sparkle | 0.45 s, 55/s, 0.9 |
| 6.72 · 6.76 · 6.80 · 6.85 · 6.90 | pluck | A5, C6, E6, G5, B5, 0.35, pan de la −0.5 la +0.5 |
| 6.90 | whoosh | 0.28 s, 500 → 2600 Hz, 0.5 |
| 7.78 | whoosh | 0.42 s, 400 → 4400 Hz, 0.8, vârf la 85% (ieșirea „Sonnet”) |
| 8.12 | whoosh | 0.3 s, 3600 → 700 Hz, 0.55, vârf la 30% |
| 8.30 | click | 1900 Hz, 0.5 (apare inelul) |
| 8.62 | pop | 700 Hz, 0.8 |
| 8.62 · 8.645 · 8.67 · 8.695 | pluck | A5, C6, E6, A6, 0.4, pan −0.6 → +0.6 |
| 8.62 | sparkle | 0.45 s, 45/s, 0.9 |
| 9.02 | whoosh | 0.45 s, 600 → 2800 Hz, 0.45, pan +0.6 → +0.2, vârf la 70% |
| 9.35 | whoosh | 0.8 s, 1200 → 500 Hz, 0.35, pan +0.9 → −0.9 (luminile indigo) |
| 11.12 | riser | 0.58 s, 0.9 |
| 11.71 | impact + kick + crash + sub | impact 0.95, coadă 1.4; kick 1.0; crash 0.55; sub A1 1.2 s, care alunecă de la A2 (volum 0.6) |
| 11.72 · 11.77 · 11.925 · 12.01 · 12.095 · 12.205 · 12.316 · 12.43 · 12.545 | pluck | câte una pentru fiecare literă care aterizează: A4, E5, C5, E5, G5, A5, B5, C6, E6; volum 0.45, pan de la −0.6 la +0.6 |

---

## 6. Verificare: ce trebuie să vezi la momente-cheie

| t (s) | Imaginea corectă |
|---|---|
| 0.000 | Ecran aproape uniform gri-cald (#403c3b), foarte blurat: caseta e la 4.2×. |
| 0.200 | Caseta la 1.14× (x 118 → 1815, y 395 → 741), blur 4.8. Vigneta albastră la maxim pe margini. Capsula cyan la (518, 94) px casetă, înclinată −12°. Textul e dezvăluit de la capătul din dreapta până la capsulă. |
| 0.500 | Caseta clară, x 222 → 1711, y 416 → 720. „Hey Claude, can you help.....” alb, toate cele 9 iconițe la locul lor. |
| 0.767 | În casetă scrie doar „Hey ”. |
| 1.100 | Caseta: stânga 365, sus 384.5, scara 1.158. Textul „Show me what Opus 5.5 can do” și cursorul. |
| 1.700 | Meniul complet deschis, cu „Sonnet 5” evidențiat. Caseta: stânga 58, sus 246, scara 1.257. |
| 2.100 | Evidențierea pe „Opus 5.5”, „max” cyan, lumina albastră sub meniu. Caseta: stânga 1, sus 124, scara 1.278. |
| 2.600 | Se vede doar partea de jos a casetei (sus −121), la 67% opacitate, blurată vertical. Controlul segmentat e centrat în (958, 984). |
| 3.000 | Controlul (1309 × 205) centrat în (873, 649), cu pilula gri pe „Cowork”. Arcul albastru la baza cadrului. |
| 3.300 | După tăietură: controlul la 2.107×, centrat în (566, 593). Pilula (centru local 705, lățime 280) e încă gri și alunecă. |
| 3.600 | Controlul centrat în (186, 569). Pilula e albastră, pe „Claude Code”. Umplerea albastră pornește de la 68% din lățime. |
| 4.400 | Controlul, la ≈ 67% opacitate, aproape a ieșit pe stânga (centru −772). Dârele neon sunt în cadru. „Opus” e la (1975, 138), −48°. |
| 4.600 | „Opus” la (1598, 474), −25°, pe curba dârei de sus. |
| 5.000 | „Opus” orizontal la (1047, 561). Dârele se retrag spre stânga. |
| 5.500 | După tăietură: „Opus” la 1.42×, în (1118, 547), rotit 2.2°, rotateY 17°, cu halou. Lumina albastră alunecă spre stânga. |
| 5.833 | Bilă albă cu Ø 152 la (938, 173.4). Liniuța are 191 px, la y 609.5. Arcurile cyan și haloul violet sunt vizibile. |
| 6.300 | Bilă cu Ø 57, alungită vertical, la (948.8, 404.7). |
| 6.600 | „Fable” în vârful săriturii (yi 365), cu literele pe arc. Liniuța are 167 px. |
| 6.900 | „Fable” așezat pe x 925 (yi 556). Lumina indigo începe să urce. |
| 7.300 | „Sonnet” alb la (925, 543.7). „Fable” a dispărut. |
| 8.000 | „Sonnet” la (911.3, 294.2), ușor blurat vertical. |
| 8.667 | Butonul la (935.5, 580), cu inelul albastru-deschis aprins și lumina din spate la maxim. Fundal bleumarin cu colțuri albastre. Cele 6 iconițe albastre tocmai au apărut. |
| 9.500 | Butonul la (875.8, 508.5). „TRY CLAUDE” e alb, centrat la x ≈ 1375. |
| 10.100 | Butonul la x ≈ 622, cu nuanță lavandă: luminile indigo trec prin spatele lui. |
| 11.600 | Cadru static: butonul la (≈ 601, 508.2), „TRY CLAUDE” centrat la (≈ 1108, 517). |
| 11.750 | Ecran negru. „A” e mare (≈ 2.6×), roz-închis, îngust (rotateY ≈ 73°), în stânga locului său. |
| 12.100 | „A” e aproape așezat (1.12×). „c” e în dreapta, la 1.42×, pe jumătate roz. „n” și „t” au aterizat, „h” e în cădere. |
| 12.900 | „Anthropic” complet, roz, centrat (x 961.5, linia de bază 599). |
| 14.100 | „Anthropic”: stânga albă, dreapta încă roz („A” 100% alb … „c” 16% alb). |

**Greșeli frecvente de evitat**
- Cursorul **nu clipește**, iar caseta **nu are umbră**.
- Iconițele sunt **decupate** de marginea casetei când urcă; meniul **nu** e decupat.
- După tăieturi, controlul și „Opus” apar **deja mărite**. Nu anima zoom-ul.
- Textul tastat se termină cu un **spațiu**, deci cursorul sare la 1.1 s.
- Pilula de pe „Claude Code” atinge capătul drept al șinei. Nu e centrată sub etichetă.
- „TRY CLAUDE” și butonul se mișcă **împreună**, la distanța din tabel.
- În S7 literele sunt straturi separate, fără kerning între ele; perspectiva e comună (600 px).
- Folosește fonturile exacte: Roboto 400 și Inter 400. Alt font schimbă toate pozițiile calculate.

---

## Anexa A: Iconițe (SVG, `viewBox="0 0 100 100"`, fără umplere, dacă nu se spune altfel)

Grosimea `stroke-width` e în unitățile viewBox. În px: grosime × mărime / 100.

```svg
<!-- 1. Plus: stroke-width 12.5, capete drepte -->
<path d="M50 6 V94 M6 50 H94" stroke="#fff" stroke-width="12.5" stroke-linecap="butt"/>

<!-- 2. Glob: stroke-width 5 -->
<g stroke="#fff" stroke-width="5" fill="none">
  <circle cx="50" cy="50" r="46"/>
  <ellipse cx="50" cy="50" rx="21" ry="46"/>
  <path d="M50 4 V96 M4 50 H96 M10 29 H90 M10 71 H90"/>
</g>

<!-- 3. Pensulă: stroke-width 6.5, colțuri și capete rotunde -->
<g stroke="#fff" stroke-width="6.5" stroke-linejoin="round" stroke-linecap="round" fill="none">
  <rect x="50" y="4" width="18" height="44" rx="3" transform="rotate(38 59 26)"/>
  <path d="M8 92 L30 70 L52 90"/>
</g>

<!-- 4. Imagine cu scânteie și cursor: stroke-width 6.5, rotund -->
<g stroke="#fff" stroke-width="6.5" stroke-linejoin="round" stroke-linecap="round" fill="none">
  <path d="M40 84 H14 Q6 84 6 76 V14 Q6 6 14 6 H80 Q88 6 88 14 V44"/>
  <path d="M30 70 Q24 50 38 36 Q38 52 48 46 Q46 30 56 22 Q60 40 66 46"/>
  <path d="M46 52 L96 72 L74 78 L64 98 Z"/>
</g>

<!-- 5. „A” de tip App Store: stroke-width 9, rotund -->
<g stroke="#fff" stroke-width="9" stroke-linecap="round" stroke-linejoin="round">
  <path d="M16 94 L60 4"/><path d="M84 94 L40 4"/><path d="M4 60 H96"/>
</g>

<!-- 8. Microfon: stroke-width 7, capsula plină -->
<g stroke="#fff" stroke-width="7" stroke-linecap="round" fill="none">
  <rect x="33" y="3" width="34" height="58" rx="17" fill="#fff"/>
  <path d="M20 44 Q20 76 50 76 Q80 76 80 44"/>
  <path d="M50 76 V96 M32 96 H68"/>
</g>

<!-- 9. Trimite: disc alb, săgeată neagră, stroke-width 9 -->
<circle cx="50" cy="50" r="50" fill="#fff"/>
<path d="M50 76 V26 M30 45 L50 25 L70 45" stroke="#000" stroke-width="9" stroke-linecap="round" stroke-linejoin="round" fill="none"/>

<!-- Thumbs up (butonul like și cele 6 iconițe albastre): umplere plină, fără contur -->
<rect x="4" y="44" width="17" height="47" rx="2.5" fill="#fff"/>
<path fill="#fff" d="M28 47 L46 23 Q50 9 57 9 Q66 11 64 25 L61 39 L86 39 Q96 40 94 49 Q93 54 89 55 Q96 58 93 65 Q91 68 87 68 Q93 71 90 78 Q88 81 84 81 Q88 85 85 90 Q82 93 76 93 L38 93 Q28 93 28 83 Z"/>
```

## Anexa B: Interpolarea tabelelor T (spline cubic monoton Fritsch–Carlson)

```js
// samples = [[t0, v0], [t1, v1], ...], timpi strict crescători
function makeTrack(samples) {
  const n = samples.length, xs = samples.map(s => s[0]), ys = samples.map(s => s[1]);
  if (n === 1) return () => ys[0];
  const d = [];                                   // pantele dintre puncte
  for (let i = 0; i < n - 1; i++) d[i] = (ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]);
  const m = new Array(n);                         // tangente
  m[0] = d[0]; m[n - 1] = d[n - 2];
  for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
  for (let i = 0; i < n - 1; i++) {               // limitatorul Fritsch–Carlson
    if (d[i] === 0) { m[i] = 0; m[i + 1] = 0; continue; }
    const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
    if (s > 9) { const k = 3 / Math.sqrt(s); m[i] = k * a * d[i]; m[i + 1] = k * b * d[i]; }
  }
  return (t) => {
    if (t <= xs[0]) return ys[0];
    if (t >= xs[n - 1]) return ys[n - 1];
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (xs[mid] <= t) lo = mid; else hi = mid; }
    const h = xs[hi] - xs[lo], s = (t - xs[lo]) / h, s2 = s * s, s3 = s2 * s;
    return (2 * s3 - 3 * s2 + 1) * ys[lo] + (s3 - 2 * s2 + s) * h * m[lo]
         + (-2 * s3 + 3 * s2) * ys[hi] + (s3 - s2) * h * m[hi];
  };
}

// Tabelele K: liniar între chei; easing-ul unei chei se aplică segmentului care ajunge la ea.
function keys(t, kf) {             // kf = [[t, v, easing?], ...]
  if (t <= kf[0][0]) return kf[0][1];
  for (let i = 1; i < kf.length; i++) {
    const [t1, v1, e] = kf[i], [t0, v0] = kf[i - 1];
    if (t <= t1) { const p = t1 === t0 ? 1 : (t - t0) / (t1 - t0); return v0 + (v1 - v0) * (e ? e(p) : p); }
  }
  return kf[kf.length - 1][1];
}
```
