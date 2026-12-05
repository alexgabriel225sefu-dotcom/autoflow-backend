#!/usr/bin/env python3

import argparse, json, os, re, shutil, subprocess, sys, tempfile

WIN, OV = 6.0, 1.5
WHITELIST = ('genul', 'asa')
SCRATCH = os.environ.get('SCRATCHPAD', tempfile.gettempdir())
HERE = os.path.dirname(os.path.abspath(__file__))


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def duration(src):
    return float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                      '-of', 'csv=p=0', src]).stdout.strip())


def silences(src, th, d, ss=None, t=None):
    cmd = ['ffmpeg', '-hide_banner']
    if ss is not None:
        cmd += ['-ss', f'{ss:.2f}', '-t', f'{t:.2f}']
    cmd += ['-i', src, '-af', f'silencedetect=n={th}:d={d}', '-f', 'null', '-']
    out = run(cmd).stderr
    off = ss or 0.0
    return [(float(a) + off, float(b) + off) for a, b in
            zip(re.findall(r'silence_start: ([\d.]+)', out),
                re.findall(r'silence_end: ([\d.]+)', out))]


def transcribe_chunk(src, model, ss, t, word_level=False):
    chunk = tempfile.mktemp(suffix='.wav')
    oj = tempfile.mktemp()
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{ss:.2f}', '-t', f'{t:.2f}',
         '-i', src, '-ar', '16000', '-ac', '1', chunk])
    cmd = ['whisper-cli', '-m', model, '-f', chunk, '-l', 'ro', '-oj', '-of', oj, '-np']
    if word_level:
        cmd += ['-ml', '1']
    run(cmd)
    try:
        toks = json.load(open(oj + '.json'))['transcription']
    except Exception:
        toks = []
    os.unlink(chunk)
    if os.path.exists(oj + '.json'):
        os.unlink(oj + '.json')
    return toks


def key(s):
    return re.sub(r'[^a-zăâîșț0-9]', '', s.lower())


def assembly_words(src, api_key):
    import urllib.request
    cache = os.path.join(SCRATCH, 'aai-' + re.sub(r'[^A-Za-z0-9]', '_',
                                                  os.path.basename(src)) + '.json')
    if os.path.exists(cache):
        data = json.load(open(cache))
    else:
        hdr = {'authorization': api_key}
        req = urllib.request.Request('https://api.assemblyai.com/v2/upload',
                                     data=open(src, 'rb').read(), headers=hdr)
        up = json.loads(urllib.request.urlopen(req).read())
        body = json.dumps({'audio_url': up['upload_url'],
                           'language_code': 'ro',
                           'punctuate': True,
                           'format_text': False,
                           'disfluencies': True}).encode()
        req = urllib.request.Request('https://api.assemblyai.com/v2/transcript',
                                     data=body,
                                     headers={**hdr, 'content-type': 'application/json'})
        tid = json.loads(urllib.request.urlopen(req).read())['id']
        import time as _t
        while True:
            req = urllib.request.Request(
                f'https://api.assemblyai.com/v2/transcript/{tid}', headers=hdr)
            data = json.loads(urllib.request.urlopen(req).read())
            if data['status'] in ('completed', 'error'):
                break
            _t.sleep(3)
        if data['status'] == 'error':
            sys.exit(f"AssemblyAI: {data.get('error')}")
        json.dump(data, open(cache, 'w'))
    return [[w['start'] / 1000, w['end'] / 1000, w['text']]
            for w in data.get('words', [])]


def window_words(src, model):
    total = duration(src)
    words = []
    t = 0.0
    while t < total:
        toks = transcribe_chunk(src, model, t, WIN, word_level=True)
        cur = None
        for tk in toks:
            tx = tk['text']
            t0 = tk['offsets']['from'] / 1000
            t1 = tk['offsets']['to'] / 1000
            if t0 >= WIN - OV and t + WIN < total:
                continue
            if tx.startswith(' ') or cur is None:
                if cur:
                    words.append(cur)
                cur = [t + t0, t + t1, tx.strip()]
            else:
                cur[1] = t + t1
                cur[2] += tx.strip()
        if cur:
            words.append(cur)
        t += WIN - OV
    words = [w for w in words if w[2].strip()]
    words.sort()
    dd = []
    for w in words:
        if dd and abs(w[0] - dd[-1][0]) < 1.2 and key(w[2]) == key(dd[-1][2]):
            continue
        dd.append(w)
    clean = []
    for i, w in enumerate(dd):
        if i + 1 < len(dd) and dd[i + 1][0] - w[0] < 0.5 and \
           key(dd[i + 1][2]).startswith(key(w[2])) and key(w[2]) != key(dd[i + 1][2]):
            continue
        clean.append(w)
    return clean


def find_flags(words):
    flags = []
    for i in range(len(words) - 1):
        big = (key(words[i][2]), key(words[i + 1][2]))
        for j in range(i + 2, min(i + 16, len(words) - 1)):
            if words[j][0] - words[i][0] > 5.0:
                break
            if (key(words[j][2]), key(words[j + 1][2])) == big:
                flags.append((words[i][0], words[j][0], ' '.join(
                    [words[i][2], words[i + 1][2]])))
    merged = []
    for f in flags:
        if merged and f[0] - merged[-1][0] < 2.0:
            continue
        merged.append(f)
    return merged


def triage(src, model, flag):
    t1, t2, phrase = flag
    if any(w in key(phrase) for w in WHITELIST):
        return ('INTENTIONAT (vizual A/B)', None)
    a, b = max(0, t1 - 1.5), t2 + 4.0
    sil = silences(src, '-30dB', 0.12, ss=a, t=b - a)
    bursts = []
    cur = a
    for s0, s1 in sil:
        if s0 > cur + 0.05:
            bursts.append((cur, s0))
        cur = max(cur, s1)
    if cur < b - 0.05:
        bursts.append((cur, b))
    if len(bursts) < 2:
        return ('RETORIC/ECOU (o singura rafala fluenta)', None)
    texts = []
    for b0, b1 in bursts:
        toks = transcribe_chunk(src, model, max(0, b0 - 0.05), b1 - b0 + 0.15)
        texts.append((b0, b1, ' '.join(s['text'].strip() for s in toks).strip()))
    for i in range(len(texts) - 1):
        ki = key(texts[i][2])
        if not ki or len(ki) < 4:
            continue
        for j in range(i + 1, len(texts)):
            kj = key(texts[j][2])
            if kj.startswith(ki[:max(6, int(len(ki) * 0.6))]) and len(kj) > len(ki):
                cut = (round(texts[i][0] - 0.05, 2), round(texts[j][0] - 0.05, 2))
                detail = ' | '.join(f'[{t0:.1f}-{t1:.1f}] "{tx}"' for t0, t1, tx in texts)
                return (f'ABORT -> taie {cut[0]}-{cut[1]}  ({detail})', cut)
    detail = ' | '.join(f'[{t0:.1f}-{t1:.1f}] "{tx}"' for t0, t1, tx in texts)
    return (f'NEDECIS — verifica manual: {detail}', None)


def purge_window_echoes(src, model, words):
    removed = []
    i = 0
    while i < len(words) - 3:
        b1 = (key(words[i][2]), key(words[i + 1][2]))
        j = i + 2
        hit = None
        while j < len(words) - 1 and words[j][0] - words[i][0] < 2.4:
            if (key(words[j][2]), key(words[j + 1][2])) == b1:
                hit = j
                break
            j += 1
        if hit is not None:
            a = max(0, words[i][0] - 0.8)
            b = words[hit + 1][1] + 0.8
            toks = transcribe_chunk(src, model, a, b - a)
            text = key(' '.join(s['text'] for s in toks))
            needle = b1[0] + b1[1]
            if text.count(needle) <= 1:
                del words[hit:hit + 2]
                removed.append((round(words[i][0], 1), ' '.join(
                    [words[i][2], words[i + 1][2]])))
                continue
        i += 1
    if removed:
        print('ecouri de fereastra eliminate din SRT:', removed)
    return words


def build_srt(src, model, dst_srt, engine='whisper', aai_key=''):
    if engine == 'assemblyai':
        words = assembly_words(src, aai_key)
    else:
        words = window_words(src, model)
        words = purge_window_echoes(src, model, words)
    flags = find_flags(words)
    legit = [f for f in flags]
    print('QA cuvinte pe fisierul livrat:',
          [(round(f[0], 1), f[2]) for f in legit] if legit else 'OK — zero')
    cues = []
    cur = [words[0]]
    for w in words[1:]:
        if w[0] - cur[-1][1] > 0.5 or len(cur) >= 9:
            cues.append(cur)
            cur = [w]
        else:
            cur.append(w)
    cues.append(cur)

    def ts(x):
        h = int(x // 3600); m = int(x % 3600 // 60)
        s = int(x % 60); ms = int(round((x - int(x)) * 1000))
        return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'
    out = ''
    for i, c in enumerate(cues, 1):
        out += f'{i}\n{ts(c[0][0])} --> {ts(c[-1][1])}\n{" ".join(w[2] for w in c)}\n\n'
    open(dst_srt, 'w').write(out)
    print(f'SRT 1:1: {len(cues)} replici -> {dst_srt}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mod', choices=['analiza', 'finala'])
    ap.add_argument('src')
    ap.add_argument('out', nargs='?')
    ap.add_argument('--cuts', default='')
    ap.add_argument('--no-snap', default='')
    ap.add_argument('--model', default=os.environ.get('WHISPER_MODEL', ''))
    ap.add_argument('--engine', choices=['whisper', 'assemblyai'],
                    default='assemblyai' if os.environ.get('ASSEMBLYAI_API_KEY')
                    else 'whisper')
    args = ap.parse_args()

    def get_words(src_):
        if args.engine == 'assemblyai':
            return assembly_words(src_, os.environ['ASSEMBLYAI_API_KEY'])
        return window_words(src_, args.model)

    backup = os.path.join(SCRATCH, 'backup-' + re.sub(r'[^A-Za-z0-9.]', '_',
                                                      os.path.basename(args.src)))
    if not os.path.exists(backup):
        shutil.copy(args.src, backup)
        print(f'backup: {backup}')
    src = backup

    if args.mod == 'analiza':
        print(f'durata: {duration(src):.1f}s — scanez reluari...')
        words = get_words(src)
        flags = find_flags(words)
        if args.engine == 'assemblyai':
            for w in words:
                if w[1] - w[0] > 1.2 and not any(
                        abs(w[0] - f[0]) < 3.0 for f in flags):
                    flags.append((w[0], w[1], f'CUVANT INTINS: "{w[2]}" '
                                  f'({w[1]-w[0]:.1f}s)'))
            flags.sort()
        print(f'{len(words)} cuvinte, {len(flags)} steaguri\n')
        cuts = []
        for f in flags:
            verdict, cut = triage(src, args.model, f)
            print(f'~{f[0]:6.1f}s "{f[2]}"\n    {verdict}')
            if cut:
                cuts.append(cut)
        if cuts:
            cstr = ','.join(f'{a}-{b}' for a, b in cuts)
            nstr = ','.join(str(x) for c in cuts for x in c)
            print(f'\npropunere:\n  --cuts "{cstr}" --no-snap "{nstr}"')
        print('\nVERIFICA verdictele inainte de pasul "finala".')
        return

    out_base = args.out
    tmp_m4a = tempfile.mktemp(suffix='.m4a')
    cmd = [sys.executable, os.path.join(HERE, 'clean-voice.py'), src, tmp_m4a]
    if args.cuts:
        cmd += ['--cuts', args.cuts]
    if args.no_snap:
        cmd += ['--no-snap', args.no_snap]
    r = subprocess.run(cmd, env={**os.environ, 'WHISPER_MODEL': args.model})
    if r.returncode:
        sys.exit(1)
    wav = out_base + '.wav'
    run(['ffmpeg', '-y', '-v', 'error', '-i', tmp_m4a,
         '-ar', '48000', '-c:a', 'pcm_s16le', wav])
    os.unlink(tmp_m4a)
    print(f'livrat: {wav} ({duration(wav):.1f}s)')
    build_srt(wav, args.model, out_base + '.srt',
              engine=args.engine,
              aai_key=os.environ.get('ASSEMBLYAI_API_KEY', ''))


if __name__ == '__main__':
    main()
