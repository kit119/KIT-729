"""
kit-liner.py
--------------------------------
แยกบรรทัดจากภาพจารึกกุโสดอร์ (ขาว-ดำ ตัวอักษรพม่าชิดกันมาก) ทีละแถว
แล้วนำมาเรียงใหม่เป็น "หน้าหนังสือ" และทำ OCR รายบรรทัดพร้อมบันทึกคู่ไฟล์ debug

ใช้งาน:
    python kit-liner.py 001-A-01.tif --outdir out --ocr --debug
    python kit-liner.py file.zip --outdir out --ocr --zip-out
"""
import argparse
import csv
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from scipy.signal import find_peaks

IMG_EXT = {".webp", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}


# ----------------------------------------------------------------- IO
def iter_inputs(src: Path):
    """yield (stem, BGR or Gray image)"""
    if src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src) as z:
            for name in sorted(z.namelist()):
                p = Path(name)
                if p.suffix.lower() in IMG_EXT and not p.name.startswith((".", "_")):
                    data = np.frombuffer(z.read(name), np.uint8)
                    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
                    if img is not None:
                        yield p.stem, img
    else:
        img = cv2.imread(str(src), cv2.IMREAD_UNCHANGED)
        if img is None:
            from PIL import Image
            img = np.array(Image.open(src))
            if img.ndim == 3 and img.shape[2] >= 3:
                img = cv2.cvtColor(img[:, :, :3], cv2.COLOR_RGB2BGR)
        yield src.stem, img


def to_ink(img: np.ndarray, min_dot_area: int = 6) -> np.ndarray:
    """แปลงภาพ (สีหรือขาวดำ) เป็น mask uint8: หมึก=255 พื้น=0
    พร้อมกรองตัวอักษรหัวเรื่องสีแดง (ถ้าภาพเป็นสี) และลบจุดรบกวนขนาดเล็ก"""
    if img.ndim == 3:
        b, g, r = cv2.split(img[:, :, :3])
        # ตรวจจับหมึกสีแดงจัด (หัวเรื่องจารึก) แล้วกลบเป็นพื้นขาวก่อนแปลงขาวดำ
        red_mask = (r.astype(np.int16) - np.maximum(g, b).astype(np.int16)) > 45
        gray = cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY)
        if np.any(red_mask):
            # ขยาย mask สีแดงเล็กน้อยเพื่อเก็บขอบสระสีแดงให้หมด
            rm_u8 = cv2.dilate(red_mask.astype(np.uint8) * 255, np.ones((5, 5), np.uint8))
            gray = gray.copy()
            gray[rm_u8 > 0] = 255
    else:
        gray = img.copy()

    # ลด noise เบาๆ ก่อน threshold เพื่อไม่ให้จุดด่างแตกเป็นเม็ดเล็กๆ
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    _, bw = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if bw.mean() < 127:
        bw = 255 - bw
    ink = 255 - bw

    # ลบจุดขยะขนาดเล็กมาก (speckle noise)
    if min_dot_area > 1:
        n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        keep = np.ones(n, bool)
        keep[0] = False
        for i in range(1, n):
            if st[i, cv2.CC_STAT_AREA] < min_dot_area:
                keep[i] = False
        ink = np.where(keep[lab], 255, 0).astype(np.uint8)

    return ink


# ----------------------------------------------------------- slab split
def split_slabs(ink: np.ndarray, n=None):
    H, W = ink.shape
    col = (ink > 0).sum(0).astype(np.float32)
    col = cv2.GaussianBlur(col.reshape(1, -1), (0, 0), sigmaX=3).ravel()
    empty = col < 0.003 * H
    segs, start = [], None
    for x in range(W):
        if not empty[x] and start is None:
            start = x
        if empty[x] and start is not None:
            segs.append([start, x])
            start = None
    if start is not None:
        segs.append([start, W])
    merged = []
    for s in segs:
        if merged and s[0] - merged[-1][1] < 0.03 * W:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    merged = [s for s in merged if s[1] - s[0] > 0.15 * W]
    if n and n != len(merged):
        if n == 1:
            merged = [[0, W]]
        else:
            merged = [[int(i * W / n), int((i + 1) * W / n)] for i in range(n)]
    return merged or [[0, W]]


# -------------------------------------------------------- frame removal
def remove_frame(ink: np.ndarray, big_frac=0.18):
    """ลบกรอบศิลา ซุ้มโค้งด้านบน และเส้นที่ชิดขอบภาพ"""
    H, W = ink.shape
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = np.ones(n, bool)
    keep[0] = False
    border_margin_x = max(4, int(0.01 * W))
    border_margin_y = max(4, int(0.01 * H))
    for i in range(1, n):
        x, y, w, h, a = st[i]
        touches_border = (
            x <= border_margin_x
            or (x + w) >= (W - border_margin_x)
            or y <= border_margin_y
            or (y + h) >= (H - border_margin_y)
        )
        # กรอบหรือซุ้มขนาดใหญ่ หรือเส้นยาวตามขอบภาพ
        if h > big_frac * H or w > 0.45 * W:
            keep[i] = False
        elif touches_border and (h > 0.06 * H or w > 0.15 * W):
            keep[i] = False
    return np.where(keep[lab], 255, 0).astype(np.uint8)


# ------------------------------------------------------------- deskew
def deskew(ink: np.ndarray, rng=3.0, step=0.1):
    small = cv2.resize(ink, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    h, w = small.shape
    best, best_a = -1, 0.0
    for a in np.arange(-rng, rng + 1e-6, step):
        M = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1)
        r = cv2.warpAffine(small, M, (w, h), flags=cv2.INTER_NEAREST)
        s = np.var(r.sum(1).astype(np.float64))
        if s > best:
            best, best_a = s, a
    H, W = ink.shape
    M = cv2.getRotationMatrix2D((W / 2, H / 2), best_a, 1)
    return cv2.warpAffine(ink, M, (W, H), flags=cv2.INTER_NEAREST), best_a


# -------------------------------------------------------------- pitch
def estimate_pitch(profile, lo, hi):
    p = profile - profile.mean()
    ac = np.correlate(p, p, "full")[len(p) - 1:]
    hi = min(hi, len(ac) - 1)
    if hi <= lo:
        return float(max(10, lo))
    seg = ac[lo:hi]
    peaks, _ = find_peaks(seg)
    if len(peaks) == 0:
        return float(lo + int(np.argmax(seg)))
    return float(lo + peaks[np.argmax(seg[peaks])])


# --------------------------------------------------------------- seam
def find_seam(cost, y0, band, turn_penalty=0.03):
    """DP หาเส้นทางต้นทุนต่ำสุดซ้าย->ขวา ภายในแถบ y0±band
    เพิ่ม turn_penalty เพื่อป้องกันเส้นกระโดดขึ้นลงผ่ากลางตัวอักษร"""
    H, W = cost.shape
    lo = max(0, int(y0 - band))
    hi = min(H, int(y0 + band) + 1)
    sub = cost[lo:hi]
    h = sub.shape[0]
    acc = np.empty_like(sub)
    acc[:, 0] = sub[:, 0]
    back = np.zeros((h, W), np.int8)
    ar = np.arange(h)
    inf = np.float32(1e9)
    for x in range(1, W):
        prev = acc[:, x - 1]
        up = np.r_[inf, prev[:-1]]
        dn = np.r_[prev[1:], inf]
        stk = np.stack([up, prev, dn])
        idx = stk.argmin(0)
        acc[:, x] = sub[:, x] + stk[idx, ar] + turn_penalty * (idx != 1)
        back[:, x] = idx - 1
    y = int(np.argmin(acc[:, -1]))
    out = np.empty(W, np.int32)
    for x in range(W - 1, -1, -1):
        out[x] = y + lo
        y = min(max(y + int(back[y, x]), 0), h - 1)
    return out


def boundaries_from_profile(prof, pitch):
    """หาตำแหน่ง valley ระหว่างบรรทัด แล้วเติม/ตัดให้สม่ำเสมอ"""
    thr = 0.03 * prof.max()
    rows = np.where(prof > thr)[0]
    if len(rows) == 0:
        return []
    top, bot = int(rows[0]), int(rows[-1])
    vals, _ = find_peaks(-prof, distance=max(2, int(0.6 * pitch)))
    vals = [int(v) for v in vals if top + 0.4 * pitch < v < bot - 0.4 * pitch]
    b = [max(0, top - 2)] + vals + [min(len(prof) - 1, bot + 2)]
    out = [b[0]]
    for v in b[1:]:
        gap = v - out[-1]
        if gap < 0.6 * pitch:
            if v == b[-1]:
                out[-1] = v
            continue
        k = int(round(gap / pitch))
        if k > 1:
            base = out[-1]
            for j in range(1, k):
                out.append(int(round(base + gap * j / k)))
        out.append(v)
    return out


# ---------------------------------------------------------------- OCR
def prepare_ocr_image(line_ink: np.ndarray) -> np.ndarray:
    """เตรียมภาพบรรทัดเดียวให้พร้อมสำหรับ Tesseract (หมึกดำบนพื้นขาว)"""
    im = 255 - line_ink
    h = im.shape[0]
    if h < 65 or h > 135:
        f = 92.0 / max(1, h)
        im = cv2.resize(
            im,
            None,
            fx=f,
            fy=f,
            interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC,
        )
    # เติมขอบขาวรอบภาพช่วยให้ Tesseract จับสระบน/ล่างและตัวแรก/ตัวสุดท้ายได้ดีขึ้น
    im = cv2.copyMakeBorder(im, 28, 28, 32, 32, cv2.BORDER_CONSTANT, value=255)
    return im


def ocr_line(line_ink: np.ndarray, lang: str = "script/Myanmar", psm: int = 7) -> str:
    """ถอดข้อความจากภาพบรรทัดเดียว (หมึก=255)"""
    im = prepare_ocr_image(line_ink)
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "l.png")
        cv2.imwrite(f, im)
        r = subprocess.run(
            ["tesseract", f, "stdout", "-l", lang, "--oem", "1", "--psm", str(psm)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    return r.stdout.replace("\n", " ").strip()


def run_ocr(args, outdir: Path):
    if not shutil.which("tesseract"):
        sys.exit("ไม่พบ tesseract ใน PATH")
    path = Path(args.ocr) if args.ocr != "auto" else outdir / (Path(args.input).stem + ".txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f, ThreadPoolExecutor(max(1, args.jobs)) as ex:
        for tag, lines in args._lines:
            print(f"OCR {tag}: {len(lines)} บรรทัด (lang={args.lang}, psm={args.psm})", file=sys.stderr)
            texts = list(ex.map(lambda l: ocr_line(l, args.lang, args.psm), lines))
            f.write(f"## {tag}\n")

            # ถ้าเปิด --debug หรือ --save-lines ให้เขียน line_xxx.txt คู่กับ lines/line_xxx.png
            ld = outdir / tag / "lines"
            write_line_txts = args.debug or args.save_lines
            if write_line_txts:
                ld.mkdir(parents=True, exist_ok=True)

            for idx, t in enumerate(texts, 1):
                f.write(t + "\n")
                if write_line_txts:
                    (ld / f"line_{idx:03d}.txt").write_text(t + "\n", encoding="utf-8")
            f.write("\n")
    print(f"  -> {path}", file=sys.stderr)


# ---------------------------------------------------------- one slab
def process_slab(ink, args, tag, outdir, dbg_list, rows_csv):
    if args.scale != 1:
        ink = cv2.resize(ink, None, fx=args.scale, fy=args.scale, interpolation=cv2.INTER_CUBIC)
        ink = (ink > 127).astype(np.uint8) * 255
    clean = remove_frame(ink) if not args.keep_frame else ink
    clean, ang = deskew(clean)
    H, W = clean.shape

    # crop ตามแกน
    cs = (clean > 0).sum(0)
    rs = (clean > 0).sum(1)
    xs = np.where(cs > 0.002 * H)[0]
    ys = np.where(rs > 0.002 * W)[0]
    if len(xs) == 0 or len(ys) == 0:
        print(f"[{tag}] ไม่พบข้อความ", file=sys.stderr)
        return 0
    x0, x1 = int(xs[0]), int(xs[-1]) + 1
    y0 = int(ys[0] + args.crop_top * H)
    y1 = int(ys[-1] + 1 - args.crop_bottom * H)
    et = int(args.edge_trim * (x1 - x0))
    clean = clean[y0:y1, x0 + et : x1 - et]
    H, W = clean.shape

    prof_raw = (clean > 0).sum(1).astype(np.float32)
    if args.pitch:
        pitch = args.pitch * args.scale
    else:
        pitch = estimate_pitch(
            cv2.GaussianBlur(prof_raw.reshape(-1, 1), (1, 0), 1.5).ravel(),
            int(8 * args.scale),
            int(120 * args.scale),
        )
    sig = max(1.0, pitch / 6.0)
    prof = cv2.GaussianBlur(prof_raw.reshape(-1, 1), (1, 0), sig).ravel()
    bounds = boundaries_from_profile(prof, pitch)
    print(
        f"[{tag}] rotate={ang:+.1f}° pitch={pitch / args.scale:.1f}px lines={len(bounds) - 1}",
        file=sys.stderr,
    )
    if len(bounds) < 2:
        return 0

    # cost: ถ่วงด้วยความหนาแน่นหมึกที่เบลอตามแนวนอน
    kx = int(pitch * 3.0) | 1
    ky = max(3, int(pitch * 0.22)) | 1
    cost = cv2.GaussianBlur((clean > 0).astype(np.float32), (kx, ky), 0)

    band = args.band * pitch
    seams = [np.full(W, bounds[0], np.int32)]
    for b in bounds[1:-1]:
        seams.append(find_seam(cost, b, band, turn_penalty=args.turn_penalty))
    seams.append(np.full(W, bounds[-1], np.int32))

    # ตัดบรรทัด
    yy = np.arange(H)[:, None]
    lines = []
    for i in range(len(seams) - 1):
        top, bot = seams[i], seams[i + 1]
        ov = int(args.overlap * pitch)
        m = (yy >= (top - ov)[None, :]) & (yy < (bot + ov)[None, :])
        ys_i = slice(max(0, int(top.min()) - ov), min(H, int(bot.max()) + ov + 1))
        piece = np.where(m[ys_i], clean[ys_i], 0).astype(np.uint8)
        rr = np.where(piece.sum(1) > 0)[0]
        if len(rr) == 0:
            continue
        piece = piece[rr[0] : rr[-1] + 1]
        if piece.shape[0] < 0.28 * pitch:  # เศษขยะ
            continue
        lines.append(piece)

    # debug overlay
    if args.debug:
        dbg = cv2.cvtColor(255 - clean, cv2.COLOR_GRAY2BGR)
        for idx_s, s in enumerate(seams):
            pts = np.stack([np.arange(W), s], 1).reshape(-1, 1, 2)
            cv2.polylines(dbg, [pts], False, (0, 0, 255), 1)
            if idx_s < len(lines):
                cv2.putText(
                    dbg,
                    f"L{idx_s + 1:03d}",
                    (6, max(14, int(s[0]) + 14)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45,
                    (255, 0, 0),
                    1,
                    cv2.LINE_AA,
                )
        p = outdir / f"{tag}_debug_seams.png"
        cv2.imwrite(str(p), dbg)
        dbg_list.append(p)

    if args.ocr:
        args._lines.append((tag, lines))

    # บันทึกบรรทัดเดี่ยว (เปิดอัตโนมัติเมื่อใช้ --debug หรือ --save-lines)
    if args.save_lines or args.debug:
        ld = outdir / tag / "lines"
        ld.mkdir(parents=True, exist_ok=True)
        for i, ln in enumerate(lines, 1):
            cv2.imwrite(str(ld / f"line_{i:03d}.png"), 255 - ln)

    # เรียงเป็นหน้า
    mh = int(np.median([l.shape[0] for l in lines]))
    gap = int(args.gap * mh)
    mg = int(args.margin * args.scale)
    pw = W + 2 * mg
    pages = [lines[i : i + args.lines_per_page] for i in range(0, len(lines), args.lines_per_page)]
    pdir = outdir / tag
    pdir.mkdir(parents=True, exist_ok=True)
    n = 0
    for pi, pg in enumerate(pages, 1):
        ph = 2 * mg + sum(l.shape[0] for l in pg) + gap * (len(pg) - 1)
        canvas = np.zeros((ph, pw), np.uint8)
        y = mg
        for li, ln in enumerate(pg):
            canvas[y : y + ln.shape[0], mg : mg + ln.shape[1]] = ln
            rows_csv.append([tag, pi, li + 1, (pi - 1) * args.lines_per_page + li + 1])
            y += ln.shape[0] + gap
        cv2.imwrite(str(pdir / f"page_{pi:03d}.png"), 255 - canvas)
        n += 1
    return n


# --------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Kuthodaw inscription: lines -> book pages + line OCR")
    ap.add_argument("input", help="file.webp/png/jpg/tif หรือ file.zip (ภาพหลายไฟล์)")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--slabs", type=int, default=0, help="จำนวนแผ่นศิลาในภาพ (0=ตรวจอัตโนมัติ)")
    ap.add_argument("--scale", type=float, default=2.0, help="ขยายภาพก่อนตัด (แนะนำ 2-3)")
    ap.add_argument("--pitch", type=float, default=0, help="ระยะห่างบรรทัด(px ภาพต้นฉบับ) ถ้า auto พลาด")
    ap.add_argument("--band", type=float, default=0.35, help="ช่วงค้นหา seam ±pitch*band")
    ap.add_argument("--turn-penalty", type=float, default=0.03, help="ค่าปรับเมื่อ seam หักขึ้นลง")
    ap.add_argument("--overlap", type=float, default=0.05, help="ให้บรรทัดเกยกันเล็กน้อย (×pitch)")
    ap.add_argument("--min-dot-area", type=int, default=6, help="ลบจุดขยะเล็กกว่า N px")
    ap.add_argument("--lines-per-page", type=int, default=25)
    ap.add_argument("--gap", type=float, default=1.0, help="ช่องว่างระหว่างบรรทัด (×ความสูงบรรทัดมัธยฐาน)")
    ap.add_argument("--margin", type=int, default=40, help="ขอบหน้า px (ก่อนคูณ scale)")
    ap.add_argument("--crop-top", type=float, default=0.0, help="ตัดบนทิ้ง (สัดส่วน)")
    ap.add_argument("--crop-bottom", type=float, default=0.0)
    ap.add_argument("--edge-trim", type=float, default=0.02, help="ตัดขอบซ้าย/ขวาทิ้ง (สัดส่วน)")
    ap.add_argument("--ocr", nargs="?", const="auto", metavar="FILE.txt",
                    help="ถอดข้อความพม่าแต่ละแถวด้วย tesseract; ไม่ระบุชื่อ = <outdir>/<ชื่อไฟล์เข้า>.txt")
    ap.add_argument("--lang", default="script/Myanmar", help="tesseract language (เช่น script/Myanmar หรือ mya)")
    ap.add_argument("--psm", type=int, default=7, help="tesseract psm (7 = บรรทัดเดียว)")
    ap.add_argument("--jobs", type=int, default=4, help="จำนวน tesseract ที่รันขนาน")
    ap.add_argument("--keep-frame", action="store_true", help="ไม่ลบกรอบ")
    ap.add_argument("--save-lines", action="store_true", help="บันทึกบรรทัดเดี่ยวด้วย")
    ap.add_argument("--debug", action="store_true", help="บันทึกภาพ seam + lines/line_xxx.png + line_xxx.txt")
    ap.add_argument("--zip-out", action="store_true", help="บีบอัดผลลัพธ์เป็น <outdir>.zip")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    args._lines = []
    rows_csv, dbg_list = [["slab", "page", "line_in_page", "line_no"]], []
    body = []
    total = 0
    for stem, img in iter_inputs(Path(args.input)):
        ink = to_ink(img, min_dot_area=args.min_dot_area)
        slabs = split_slabs(ink, args.slabs or None)
        print(f"{stem}: พบ {len(slabs)} แผ่น", file=sys.stderr)
        for si, (a, b) in enumerate(slabs, 1):
            tag = f"{stem}_slab{si}"
            total += process_slab(ink[:, a:b], args, tag, outdir, dbg_list, body)

    if args.ocr:
        run_ocr(args, outdir)

    with open(outdir / "lines_index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(rows_csv[0])
        w.writerows(body)

    if args.zip_out:
        zp = outdir.with_suffix(".zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(outdir.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(outdir))
        print(f"zip -> {zp}", file=sys.stderr)
    print(f"เสร็จ: {total} หน้า -> {outdir}", file=sys.stderr)


if __name__ == "__main__":
    main()
