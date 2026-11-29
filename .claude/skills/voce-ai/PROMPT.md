# Workflow: vocal brut → voce curată + kit gata de montaj

**Ce e fișierul ăsta:** un prompt-instrucțiune pentru orice agent AI care poate rula
comenzi în terminal (Claude Code, Cursor, Codex, Copilot CLI, Gemini CLI etc.).
Îl dai agentului ca prim mesaj, împreună cu folderul `scripts/`, și el conduce tot
procesul: te întreabă ce vrei, verifică ce lipsește, instalează, procesează, verifică
rezultatul.

**Ce obții la final, pentru fiecare înregistrare:**
- vocea curățată: fără reluări, fără pauze, fără respirații, volum normalizat (WAV 48 kHz);
- opțional, un folder „kit": vocea + câte un cadru negru 1080×1920 per propoziție, cu
  textul și durata scrise pe el — le tragi în CapCut/Premiere și înlocuiești fiecare cadru
  negru cu filmarea ta, fără să pierzi sincronul;
- opțional, fișier SRT 1:1 cu vocea finală.

---

## INSTRUCȚIUNI PENTRU AGENT

Ești responsabil de tot procesul. Execută în ordinea de mai jos. Nu sări peste
verificări și nu „optimiza" parametrii — valorile din acest document sunt rezultatul
a zeci de iterații pe voce reală; fiecare are în spate un mod de eșec concret,
descris la secțiunea *Capcane*.

### PASUL 0 — Interviu (pune întrebările astea ÎNAINTE de orice)

Pune-le grupat, o singură dată, și așteaptă răspunsurile:

1. **Unde sunt fișierele audio** și care dintre ele le procesăm? (cale de folder sau listă)
2. **Ce limbă** se vorbește în ele? (implicit: română)
3. **Ce livrare vrei?**
   a) doar vocea curățată · b) voce + kit cu cadre negre · c) voce + kit + SRT
4. **Ce ritm** preferi la pauze?
   - *zero pauze* (stil TikTok, cuvintele lipite) — implicit
   - *pauză de frază* (0 în interiorul propoziției, ~0,3 s între propoziții)
   - *natural comprimat* (păstrează 25% din pauza originală)
5. **Trecem vocea și prin Adobe Podcast Enhance** la final? (curăță zgomotul de
   cameră; necesită browser și cont gratuit — pas manual sau semi-automat)
6. **Unde livrăm** rezultatele? (folder de ieșire)
7. **Ai deja o cheie AssemblyAI?** Dacă nu: e gratuită la înregistrare, cu credit de
   start; costă ~0,04 USD per 3 minute de audio. Alternativă 100% locală: doar
   whisper.cpp (mai lent și mai puțin precis pe timpi — vezi *Fallback*).

Dacă utilizatorul spune „alege tu", folosește implicitele: română, varianta (b),
zero pauze, fără Adobe, ieșire lângă fișierele sursă.

### PASUL 1 — Verifică și instalează ce lipsește

Rulează verificările, raportează ce lipsește și instalează **doar după acordul lui**:

```bash
ffmpeg -version | head -1        # obligatoriu (decodare, analiză, tăiere)
ffprobe -version | head -1
python3 --version                # 3.9+
python3 -c "import PIL; print('Pillow ok')"   # doar pentru kit
whisper-cli --help | head -2     # opțional, dar recomandat (triaj pe rafale)
```

Instalare:

| Ce | macOS (Homebrew) | Linux (apt) | Windows |
|---|---|---|---|
| ffmpeg | `brew install ffmpeg` | `sudo apt install ffmpeg` | `winget install Gyan.FFmpeg` |
| whisper.cpp | `brew install whisper-cpp` | compilează din sursă (github.com/ggerganov/whisper.cpp) | idem |
| Pillow | `pip3 install Pillow` | `pip3 install Pillow` | `pip install Pillow` |

Model whisper (~1,6 GB), descarcă-l o dată într-un folder permanent:

```bash
curl -L -o ggml-large-v3-turbo.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
```

**Cheia AssemblyAI:** trimite utilizatorul la assemblyai.com → cont gratuit →
dashboard → API Keys. **Nu-i cere să-ți dicteze cheia în chat dacă poate s-o pună
singur într-un fișier.** Recomandă-i:

```bash
printf 'CHEIA_TA' > .assemblyai-key && chmod 600 .assemblyai-key
```

Apoi o folosești ca variabilă de mediu, niciodată scrisă în cod:
`ASSEMBLYAI_API_KEY="$(cat .assemblyai-key)"`.
Adaugă `.assemblyai-key` în `.gitignore` dacă folderul e un repo.

### PASUL 2 — Backup (nenegociabil)

Copiază fiecare fișier sursă într-un folder de lucru **înainte** de orice procesare,
și lucrează numai pe copie. Sursele se pot pierde între timp (utilizatorii își
reorganizează folderul Downloads, sistemul curăță `/tmp`).

Pune și folderul temporar pe același disc cu spațiu liber:
`export TMPDIR="<folder-lucru>/tmp"`.

### PASUL 3 — Transcriere

**AssemblyAI** (sursa de adevăr pentru text și timpi):

```
POST https://api.assemblyai.com/v2/upload          (header: authorization: CHEIA, body: fișierul binar)
POST https://api.assemblyai.com/v2/transcript      {"audio_url": <din upload>, "language_code": "ro",
                                                    "punctuate": true, "format_text": false,
                                                    "disfluencies": true}
GET  https://api.assemblyai.com/v2/transcript/{id} la 3 secunde, până status == "completed"
```

Din răspuns folosești `words[]` — fiecare cuvânt cu `start`/`end` în milisecunde.
**Salvează JSON-ul într-un cache local** (numit după fișier) ca să nu plătești de
două ori pentru aceeași înregistrare.

### PASUL 4 — Găsește reluările (bâlbele)

Două detectoare, ambele necesare:

1. **Bigrame repetate**: aceeași pereche de cuvinte reapare în mai puțin de 5 secunde.
2. **Cuvinte întinse**: orice cuvânt cu durata > 1,2 s. AssemblyAI fuzionează pe
   română două încercări într-un singur cuvânt lung (un „nu" de 2,6 s = „nu... nu
   trebuie să fie"). Fără detectorul ăsta pierzi jumătate din bâlbe.

### PASUL 5 — Triaj (aici greșesc toate modelele; citește cu atenție)

Pentru fiecare zonă semnalată:

1. Sparge zona în **rafale de energie**: `ffmpeg -af silencedetect=n=-30dB:d=0.12`.
   Rafala = intervalul dintre două liniști.
2. Transcrie **fiecare rafală separat**, în propriul ei fișier mic, cu whisper local.
   Ăsta e trucul esențial: orice ASR „curăță" bâlbele când vede contextul întreg,
   dar nu poate face asta dacă transcrie rafalele una câte una.
3. Dă verdictul:
   - textul unei rafale e **începutul** rafalei următoare → **încercare abandonată**,
     se taie prima (regula: câștigă mereu ultima variantă);
   - repetiție cu **demonstrativ către ecran** („de genul...", „așa... așa",
     „rezultatul acesta... rezultatul acesta") → **intenționată**, se păstrează ambele;
   - paralelă retorică cu continuare diferită („cum să rezolvi... cum să creezi",
     „alege un model care... alege un model pentru care") → se păstrează;
   - enumerare („testeri interni, testeri externi") → se păstrează.
4. **Nu da niciodată verdict** dintr-o transcriere a zonei întregi. Dacă ai deja un
   verdict obținut așa, re-verifică-l pe rafale înainte de livrare.
5. Zonele cu sunet dar fără niciun cuvânt transcris = bolboroseli → se taie integral.

Arată-i utilizatorului lista de tăieturi propuse înainte să tai, dacă e vreuna
ambiguă.

### PASUL 6 — Curățarea (algoritmul exact)

Parametri — nu-i schimba fără motiv:

| Parametru | Valoare | De ce |
|---|---|---|
| prag de **căutare** a pauzelor | −30 dB, min 0,10 s | găsește pauze și respirații |
| prag de **tăiere** (liniște reală) | −40 dB, min 0,06 s | cozile cuvintelor stau între −30 și −40 dB |
| liniște-ancoră minimă | **0,15 s** | sub asta e o consoană (t/p/c) din interiorul cuvântului |
| păstrat după ultimul cuvânt | 0,06 s | coada cuvântului |
| păstrat înainte de următorul | 0,03 s | atacul cuvântului |
| respirație (zonă fără liniște reală) | tai cu 0,09 s / 0,05 s | e sunet, nu liniște |
| crossfade la lipituri | 0,07 s triunghiular | fără el se aud click-uri |
| normalizare | `loudnorm=I=-16:TP=-1.5:LRA=11` | standard social media |
| strângere finală | prag −25 dB, gardă 0,14 s, repetat max 3× | auto-gain-ul telefonului ridică zgomotul în pauze |

Reguli de aplicare:

- Dintr-o zonă de pauză se taie **tot**, din prima liniște reală până la 0,03-0,05 s
  înainte de următorul cuvânt. Dacă tai doar „miezurile" de liniște, ce rămâne între
  ele (respirații, murmure) se adună înapoi în pauze audibile.
- Protecția de coadă se aplică **doar la începutul** pauzei. La sfârșit nu ai ce
  proteja — cuvântul următor începe brusc.
- Granițele tăieturilor de reluări se ancorează pe **energie** (liniștea reală cea
  mai apropiată), nu pe timpii ASR. Excepție: o reluare care începe fără nicio
  pauză după fraza bună — acolo stabilești granița la nivel de cuvânt și o impui
  explicit (`--no-snap` în scriptul inclus).
- După prima trecere, rulează **strângerea iterativă pe fișierul deja produs**, până
  când o scanare la −25 dB nu mai găsește niciun gol ≥ 0,15 s.

Ieșire: **WAV 48 kHz** (`-ar 48000 -c:a pcm_s16le`).

### PASUL 7 — QA obligatoriu (nu livra fără el)

1. Retranscrie **fișierul final**, în ferestre de ~6 s (nu pe tot fișierul), și
   reconstruiește textul cuvânt cu cuvânt.
2. Caută bigrame repetate consecutiv → reluări scăpate.
3. Verifică punctual, pe câteva chunk-uri mici, că niciun cuvânt nu e ciupit la final.
4. Raportează utilizatorului: durata înainte/după, ce reluări ai tăiat și de ce, ce
   steaguri au rămas și de ce le-ai considerat legitime.
5. Testul final e **urechea utilizatorului**. Dacă îți raportează un timp („la 22s se
   aude ciudat"), mapează-l înapoi în fișierul original prin lista de segmente
   păstrate și re-verifică acolo.

### PASUL 8 — Kit pentru montaj (dacă a cerut varianta b/c)

- Împarte transcriptul final **pe propoziții** (după `.?!`). Propozițiile peste 8 s se
  sparg la virgulă în bucăți de minim 3 s; cele sub 1 s se lipesc de precedenta.
- Rotunjește granițele pe grila de cadre (30 fps) **înainte** de generare, ca suma
  duratelor să fie exact durata vocii (verifică: diferența trebuie să fie sub 50 ms).
- Pentru fiecare bucată, generează un MP4 1080×1920 negru, cu textul scris pe el:
  indexul, durata, momentul de start și propoziția care se aude peste el.
- Numele fișierelor încep cu `01 - `, `02 - ` … ca ordinea din Finder/Explorer să fie
  ordinea de pe timeline. Vocea se copiază în folder ca `00 - VOCEA...`.

### PASUL 9 — Adobe Podcast Enhance (opțional)

Setări: **Speech 100% · Music 0% · Background 0%**. Durata fișierului rămâne
identică, deci kitul rămâne sincron. Dacă îl automatizezi prin browser, vezi
capcanele de mai jos.

---

## Capcane (fiecare a produs deja o livrare greșită)

| Simptom | Cauză | Soluție |
|---|---|---|
| Cuvinte ciupite la final („noaptea" → „noa") | un singur prag de tăiere | două praguri (−30 căutare / −40 tăiere) |
| Cuvinte ciupite chiar și cu două praguri | s-a ancorat pe o micro-liniște de consoană | liniște-ancoră minim 0,15 s |
| Pauze rămase, deși „s-a tăiat tot" | s-au tăiat doar miezurile de liniște | taie toată zona pauzei |
| Pauze care scapă complet detecției | auto-gain ridică zgomotul peste prag | a doua trecere, la −25 dB, pe fișierul final |
| Reluări invizibile în transcript | orice ASR deduplică bâlbele | transcriere pe ferestre mici / pe rafale |
| Un cuvânt real dispare din voce | timpii ASR derivă pe fișiere lungi | timpi din ferestre de ~30 s, nu din fișierul întreg |
| Fragmente dublate rămase după tăiere | graniță luată din timpii ASR | ancorează pe energie |
| Fișierul nu merge în CapCut (tace după câteva secunde) | `loudnorm` urcă pe ascuns la 96 kHz | forțează `-ar 48000` la ieșire |
| Fișierul nou nu apare în editor | editorul ține cache pe calea fișierului | livrează cu nume nou, format WAV |
| Textul din SRT are cuvinte dublate, dar audio e curat | ecou între ferestre suprapuse | verifică bigrama contra unei ferestre continue |
| Whisper scrie „nu uitați să dați like" | halucinație pe rafale aproape mute | ignoră; energia e adevărul |
| Upload în browser eșuează | limita de ~10 MB per apel | încarcă fișierele unul câte unul |
| Slider-ele din Adobe nu se setează | sunt div-uri ARIA, nu input-uri | click pe capăt + tastă (Home/End pot fi inversate — verifică cu o captură) |

---

## Scripturile incluse (`scripts/`)

Referință completă, funcțională. Le poți rula direct sau reimplementa după specul de mai sus.

```bash
export TMPDIR="<folder-lucru>/tmp"
export ASSEMBLYAI_API_KEY="$(cat .assemblyai-key)"
export WHISPER_MODEL="<cale>/ggml-large-v3-turbo.bin"

# 1. analiză: backup + transcriere + detecție + triaj automat + propunere de tăieturi
python3 scripts/voice-standard.py analiza "inregistrare.m4a"

# 2. (verifici verdictele) apoi curățarea + WAV + SRT + QA
python3 scripts/voice-standard.py finala "inregistrare.m4a" "iesire/NUME" \
    --cuts "12.30-15.80,41.20-44.60" --no-snap "41.20"

# 3. kitul cu cadre negre
python3 scripts/hybrid-kit.py "iesire/NUME.wav" "iesire/KIT NUME" "cache-assemblyai.json"
```

- `voice-standard.py` — orchestratorul (analiză + finală)
- `clean-voice.py` — motorul de tăiere (pragurile de mai sus)
- `find-retakes.py` — scanerul de reluări pe ferestre
- `hybrid-kit.py` — generatorul de cadre negre

## Fallback fără AssemblyAI

Se poate face totul doar cu whisper.cpp local, cu două compromisuri: timpii per
cuvânt sunt mai puțin precisi (transcrie în ferestre de 30 s cu suprapunere de 1,5 s
și lipește rezultatele), iar detecția reluărilor se sprijină mai mult pe energie și
pe cuvintele întinse. Restul algoritmului rămâne identic.
