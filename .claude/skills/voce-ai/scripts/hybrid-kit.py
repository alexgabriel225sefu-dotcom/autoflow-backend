#!/usr/bin/env python3

import json, os, re, subprocess, sys, tempfile
from PIL import Image, ImageDraw, ImageFont

FPS = 30
FONT = '/System/Library/Fonts/Supplemental/Arial Bold.ttf'
MIN_SENT = 1.0
MAX_SENT = 8.0
MIN_PIECE = 3.0


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def duration(src):
    return float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                      '-of', 'csv=p=0', src]).stdout.strip())


def sentences_from_words(words, total):
    sents = []
    cur = []
    for w in words:
        cur.append(w)
        if w['text'].rstrip()[-1:] in '.?!':
            sents.append(cur)
            cur = []
    if cur:
        sents.append(cur)
    split = []
    for s in sents:
        s_start = s[0]['start'] / 1000
        s_end = s[-1]['end'] / 1000
        if s_end - s_start <= MAX_SENT:
            split.append(s)
            continue
        piece = []
        piece_start = s_start
        for i, w in enumerate(s):
            piece.append(w)
            rest = s_end - w['end'] / 1000
            here = w['end'] / 1000 - piece_start
            if w['text'].rstrip()[-1:] in ',;:' and here >= MIN_PIECE and rest >= MIN_PIECE:
                split.append(piece)
                piece = []
                piece_start = s[i + 1]['start'] / 1000 if i + 1 < len(s) else s_end
        if piece:
            if split and split[-1] is not None and len(split) and \
               (s_end - split[-1][-1]['end'] / 1000) < MIN_PIECE and split[-1][0] in s:
                split[-1].extend(piece)
            else:
                split.append(piece)
    sents = split
    spans = []
    for i, s in enumerate(sents):
        start = 0.0 if i == 0 else sents[i][0]['start'] / 1000
        text = ' '.join(w['text'] for w in s).strip()
        spans.append([start, text])
    merged = [spans[0]]
    for i in range(1, len(spans)):
        nxt = spans[i + 1][0] if i + 1 < len(spans) else total
        if nxt - spans[i][0] < MIN_SENT and len(merged) > 0:
            merged[-1][1] += ' ' + spans[i][1]
        else:
            merged.append(spans[i])
    return merged


def wrap(text, width=26):
    words = text.split()
    lines, cur = [], ''
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + ' ' + w).strip()
    if cur:
        lines.append(cur)
    return lines[:14]


def safe_name(text, maxwords=5):
    words = re.sub(r'[^\w\săâîșțĂÂÎȘȚ-]', '', text).split()[:maxwords]
    name = ' '.join(words)
    trans = str.maketrans('ăâîșțĂÂÎȘȚ', 'aaistAAIST')
    return name.translate(trans)[:48] or 'propozitie'


def main():
    voice, dest, cache = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(dest, exist_ok=True)
    total = duration(voice)
    words = json.load(open(cache))['words']
    spans = sentences_from_words(words, total)

    frames = [round(s[0] * FPS) for s in spans] + [round(total * FPS)]

    run(['cp', voice, os.path.join(dest, '00 - VOCEA (pune-o prima pe timeline).wav')])

    for i, (start, text) in enumerate(spans):
        f0, f1 = frames[i], frames[i + 1]
        dur = (f1 - f0) / FPS
        if dur <= 0:
            continue
        idx = f'{i + 1:02d}'
        mmss = f'{int(start // 60)}:{start % 60:04.1f}'
        lines = wrap(text)
        out = os.path.join(dest, f'{idx} - {safe_name(text)}.mp4')
        img = Image.new('RGB', (1080, 1920), (11, 11, 15))
        dr = ImageDraw.Draw(img)
        f_small = ImageFont.truetype(FONT, 42)
        f_big = ImageFont.truetype(FONT, 54)
        label = f'{idx}  |  {dur:.1f}s  |  incepe la {mmss}'
        wl = dr.textlength(label, font=f_small)
        dr.text(((1080 - wl) / 2, 300), label, font=f_small, fill=(200, 200, 210))
        y = 720
        for ln in lines:
            wln = dr.textlength(ln, font=f_big)
            dr.text(((1080 - wln) / 2, y), ln, font=f_big, fill=(255, 255, 255))
            y += 76
        png = tempfile.mktemp(suffix='.png')
        img.save(png)
        r = run(['ffmpeg', '-y', '-v', 'error', '-loop', '1', '-i', png,
                 '-t', f'{dur:.4f}', '-r', str(FPS),
                 '-c:v', 'libx264', '-preset', 'fast', '-crf', '20',
                 '-pix_fmt', 'yuv420p', out])
        os.unlink(png)
        if r.returncode:
            sys.exit(r.stderr[-400:])
    print(f'{os.path.basename(dest)}: {len(spans)} cadre + vocea ({total:.1f}s)')


if __name__ == '__main__':
    main()
