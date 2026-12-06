#!/usr/bin/env python3

import argparse, json, re, subprocess, sys, tempfile, os

FIND_TH, FIND_D = '-30dB', 0.10
CORE_TH, CORE_D = '-40dB', 0.06
BCORE_MIN = 0.15
BLIP = 0.22
PAD_TAIL = 0.06
PAD_ONSET = 0.03
BREATH_TAIL = 0.09
BREATH_ONSET = 0.05
SNAP_WIN = 1.6
SPEECH_PAD = 0.40
JUNK_MIN = 0.50


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def silences(src, th, d):
    out = run(['ffmpeg', '-hide_banner', '-i', src,
               '-af', f'silencedetect=n={th}:d={d}', '-f', 'null', '-']).stderr
    starts = [float(m) for m in re.findall(r'silence_start: ([\d.]+)', out)]
    ends = [float(m) for m in re.findall(r'silence_end: ([\d.]+)', out)]
    return list(zip(starts, ends))


def duration(src):
    return float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                      '-of', 'csv=p=0', src]).stdout.strip())


def transcribe(src, model, word_level):
    wav = tempfile.mktemp(suffix='.wav')
    run(['ffmpeg', '-y', '-v', 'error', '-i', src, '-ar', '16000', '-ac', '1', wav])
    out_json = tempfile.mktemp()
    cmd = ['whisper-cli', '-m', model, '-f', wav, '-l', 'ro', '-oj', '-of', out_json, '-np']
    if word_level:
        cmd += ['-ml', '1']
    run(cmd)
    data = json.load(open(out_json + '.json'))
    os.unlink(wav)
    os.unlink(out_json + '.json')
    return data['transcription']


def transcribe_windowed(src, model, win=30.0, overlap=1.5):
    total = duration(src)
    spans = []
    t = 0.0
    while t < total:
        chunk = tempfile.mktemp(suffix='.wav')
        run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{t:.2f}', '-t', f'{win:.2f}',
             '-i', src, '-ar', '16000', '-ac', '1', chunk])
        out_json = tempfile.mktemp()
        run(['whisper-cli', '-m', model, '-f', chunk, '-l', 'ro', '-ml', '1',
             '-oj', '-of', out_json, '-np'])
        try:
            toks = json.load(open(out_json + '.json'))['transcription']
            os.unlink(out_json + '.json')
        except (FileNotFoundError, json.JSONDecodeError):
            toks = []
        os.unlink(chunk)
        limit = win - (overlap if t + win < total else 0)
        for tk in toks:
            if not tk['text'].strip():
                continue
            t0 = tk['offsets']['from'] / 1000
            t1 = tk['offsets']['to'] / 1000
            if t0 < limit:
                spans.append([t + t0, t + min(t1, win)])
        t += win - overlap
    return spans


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src'); ap.add_argument('dst')
    ap.add_argument('--cuts', default='')
    ap.add_argument('--no-snap', default='')
    ap.add_argument('--model', default=os.environ.get('WHISPER_MODEL', ''))
    ap.add_argument('--tighten-tail', type=float, default=0.14)
    ap.add_argument('--tighten-onset', type=float, default=0.05)
    ap.add_argument('--xfade', type=float, default=0.07)
    args = ap.parse_args()

    END = duration(args.src)
    cuts = [[float(a), float(b)] for a, b in
            (p.split('-') for p in args.cuts.split(',') if p)]
    no_snap = {float(x) for x in args.no_snap.split(',') if x}

    azones_raw = silences(args.src, FIND_TH, FIND_D)
    azones = []
    for s0, s1 in azones_raw:
        if azones and s0 - azones[-1][1] < BLIP:
            azones[-1][1] = s1
        else:
            azones.append([s0, s1])
    bcores = [b for b in silences(args.src, CORE_TH, CORE_D)
              if b[1] - b[0] >= BCORE_MIN]

    for c in cuts:
        if c[0] not in no_snap:
            near = [b for b in bcores if abs(b[0] - c[0]) < SNAP_WIN]
            if near:
                b = min(near, key=lambda b: abs(b[0] - c[0]))
                c[0] = b[0] + PAD_TAIL
        if c[1] not in no_snap:
            near = [b for b in bcores if abs(b[1] - c[1]) < SNAP_WIN]
            if near:
                b = min(near, key=lambda b: abs(b[1] - c[1]))
                c[1] = b[1] - PAD_ONSET

    word_spans = transcribe_windowed(args.src, args.model)
    spans = []
    for t0, t1 in sorted(word_spans):
        if spans and t0 - spans[-1][1] < 0.5:
            spans[-1][1] = max(spans[-1][1], t1)
        else:
            spans.append([t0, t1])
    junk = []
    cur = 0.0
    for s0, s1 in spans:
        if s0 - SPEECH_PAD - cur > JUNK_MIN:
            junk.append([cur, s0 - SPEECH_PAD])
        cur = max(cur, s1 + SPEECH_PAD)
    if END - cur > 0.2:
        junk.append([cur, END])

    pause_cuts = []
    for a0, a1 in azones:
        cores = [b for b in bcores if b[0] >= a0 - 0.02 and b[1] <= a1 + 0.02]
        if cores:
            c0 = cores[0][0] + PAD_TAIL
            c1 = a1 - PAD_ONSET
            if c1 > c0:
                pause_cuts.append([c0, c1])
        else:
            c0, c1 = a0 + BREATH_TAIL, a1 - BREATH_ONSET
            if c1 - c0 > 0.05:
                pause_cuts.append([c0, c1])

    all_cuts = sorted(cuts + junk + pause_cuts)
    norm = []
    for c in all_cuts:
        if norm and c[0] <= norm[-1][1] + 0.02:
            norm[-1][1] = max(norm[-1][1], c[1])
        else:
            norm.append(list(c))

    keep = []
    cur = 0.0
    for a, b in norm:
        if a - cur > 0.06:
            keep.append((cur, a))
        cur = max(cur, b)
    if END - cur > 0.06:
        keep.append((cur, END))

    total = sum(b - a for a, b in keep)
    print(f'segmente: {len(keep)} | durata: {total:.1f}s din {END:.1f}s')

    parts = []
    for i, (a, b) in enumerate(keep):
        d = b - a
        parts.append(
            f'[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,'
            f'afade=t=in:curve=tri:d=0.010,'
            f'afade=t=out:curve=tri:st={max(0, d - 0.010):.3f}:d=0.010[s{i}]')
    concat = ''.join(f'[s{i}]' for i in range(len(keep)))
    fc = ';'.join(parts) + \
        f';{concat}concat=n={len(keep)}:v=0:a=1,loudnorm=I=-16:TP=-1.5:LRA=11[out]'
    script = tempfile.mktemp(suffix='.txt')
    open(script, 'w').write(fc)
    r = run(['ffmpeg', '-y', '-v', 'error', '-i', args.src,
             '-filter_complex_script', script, '-map', '[out]',
             '-ar', '48000', '-c:a', 'aac', '-b:a', '192k', args.dst])
    if r.returncode:
        sys.exit(r.stderr)
    print(f'scris: {args.dst}')

    for _ in range(3):
        gaps = [g for g in silences(args.dst, '-25dB', 0.15)]
        if not gaps:
            break
        tcuts = []
        for g0, g1 in gaps:
            c0, c1 = g0 + args.tighten_tail, g1 - args.tighten_onset
            if c1 - c0 > 0.02:
                tcuts.append([c0, c1])
        if not tcuts:
            break
        dlen = duration(args.dst)
        tkeep = []
        cur = 0.0
        for a, b in tcuts:
            if a - cur > 0.05:
                tkeep.append((cur, a))
            cur = max(cur, b)
        if dlen - cur > 0.05:
            tkeep.append((cur, dlen))
        parts = []
        if args.xfade > 0 and len(tkeep) > 1:
            for i, (a, b) in enumerate(tkeep):
                parts.append(f'[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[s{i}]')
            chain = '[s0]'
            for i in range(1, len(tkeep)):
                outl = f'[x{i}]' if i < len(tkeep) - 1 else '[out]'
                parts.append(f'{chain}[s{i}]acrossfade=d={args.xfade}:c1=tri:c2=tri{outl}')
                chain = outl
            fc = ';'.join(parts)
        else:
            for i, (a, b) in enumerate(tkeep):
                d = b - a
                parts.append(
                    f'[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,'
                    f'afade=t=in:curve=tri:d=0.010,'
                    f'afade=t=out:curve=tri:st={max(0, d - 0.010):.3f}:d=0.010[s{i}]')
            concat = ''.join(f'[s{i}]' for i in range(len(tkeep)))
            fc = ';'.join(parts) + f';{concat}concat=n={len(tkeep)}:v=0:a=1[out]'
        script = tempfile.mktemp(suffix='.txt')
        open(script, 'w').write(fc)
        tmp_out = tempfile.mktemp(suffix='.m4a')
        r = run(['ffmpeg', '-y', '-v', 'error', '-i', args.dst,
                 '-filter_complex_script', script, '-map', '[out]',
                 '-ar', '48000', '-c:a', 'aac', '-b:a', '192k', tmp_out])
        if r.returncode:
            sys.exit(r.stderr)
        os.replace(tmp_out, args.dst)
        print(f'strans: {len(tcuts)} goluri ramase -> {duration(args.dst):.1f}s')

    print('--- TEST FINAL (retranscriere) ---')
    segs = transcribe(args.dst, args.model, word_level=False)
    words = []
    for s in segs:
        words += s['text'].lower().split()
    dupes = []
    for i in range(len(words) - 3):
        if words[i] == words[i + 2] and words[i + 1] == words[i + 3]:
            dupes.append(' '.join(words[i:i + 4]))
    if dupes:
        print('POSIBILE RELUARI RAMASE:', dupes)
    else:
        print('OK: nicio bigrama repetata consecutiv.')
    print(' '.join(w for s in segs for w in s['text'].split()))


if __name__ == '__main__':
    main()
