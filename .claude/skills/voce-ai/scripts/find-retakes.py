#!/usr/bin/env python3

import subprocess, json, tempfile, os, re, sys

WIN, OV = 6.0, 1.5
MAX_GAP = 5.0
WHITELIST = ('genul', 'asa')


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def main():
    src = sys.argv[1]
    model = os.environ.get('WHISPER_MODEL', '')
    total = float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                       '-of', 'csv=p=0', src]).stdout.strip())
    words = []
    t = 0.0
    while t < total:
        chunk = tempfile.mktemp(suffix='.wav')
        oj = tempfile.mktemp()
        run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{t:.2f}', '-t', f'{WIN}',
             '-i', src, '-ar', '16000', '-ac', '1', chunk])
        run(['whisper-cli', '-m', model, '-f', chunk, '-l', 'ro', '-ml', '1',
             '-oj', '-of', oj, '-np'])
        try:
            toks = json.load(open(oj + '.json'))['transcription']
        except Exception:
            toks = []
        cur = None
        for tk in toks:
            tx = tk['text']
            t0 = tk['offsets']['from'] / 1000
            if t0 >= WIN - OV and t + WIN < total:
                continue
            if tx.startswith(' ') or cur is None:
                if cur:
                    words.append(cur)
                cur = [t + t0, tx.strip()]
            else:
                cur[1] += tx.strip()
        if cur:
            words.append(cur)
        os.unlink(chunk)
        os.unlink(oj + '.json')
        t += WIN - OV

    norm = [(w[0], re.sub(r'[^a-zăâîșț0-9]', '', w[1].lower())) for w in words]
    norm = [(t_, w) for t_, w in norm if w]
    dedup = []
    for tt, w in sorted(norm):
        if any(w == pw and abs(tt - pt) < 0.7 for pt, pw in dedup[-6:]):
            continue
        dedup.append((tt, w))

    flags = []
    for i in range(len(dedup) - 1):
        big = (dedup[i][1], dedup[i + 1][1])
        for j in range(i + 2, min(i + 16, len(dedup) - 1)):
            if dedup[j][0] - dedup[i][0] > MAX_GAP:
                break
            if (dedup[j][1], dedup[j + 1][1]) == big:
                if any(w in big for w in WHITELIST):
                    continue
                flags.append((dedup[i][0], dedup[j][0], ' '.join(big)))
    merged = []
    for f in flags:
        if merged and f[0] - merged[-1][0] < 2.0:
            continue
        merged.append(f)
    print(f'{len(dedup)} cuvinte, {len(merged)} zone suspecte:')
    for f in merged:
        print(f'  ~{f[0]:6.1f}s si ~{f[1]:6.1f}s: "{f[2]}"')
    print('\nVerifica fiecare zona cu un chunk word-level inainte sa tai.')


if __name__ == '__main__':
    main()
