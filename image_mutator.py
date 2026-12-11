"""이미지 RGB 값 미세 변형 백엔드 (중복 이미지 해시/픽셀 회피용).

원본과 육안상 차이는 거의 없도록 R/G/B 채널별 미세 시프트 + 소수 픽셀 노이즈를 적용하고
EXIF 메타데이터를 제거해 매번 다른 파일 해시와 RGB 값을 생성한다.

CLI 사용:
  python image_mutator.py <이미지_또는_폴더> [--delta 3]
"""
import argparse
import random
from pathlib import Path

from PIL import Image, ImageOps

from common import IMAGE_EXT


def _channel_lut(delta: int) -> list[int]:
    return [max(0, min(255, v + delta)) for v in range(256)]


def mutate_image(src: Path, dst: Path | None = None, rgb_delta: int = 3, pixel_nudges: int = 64,
                 max_side: int = 1600) -> Path:
    """src 이미지의 R/G/B 채널과 일부 픽셀 RGB 값을 미세 변형하고 필요 시 리사이즈해 dst에 저장."""
    src = Path(src)
    dst = Path(dst) if dst else src
    delta = max(1, int(rgb_delta))

    with Image.open(src) as raw:
        im = ImageOps.exif_transpose(raw)
        if max_side and max(im.size) > max_side:
            im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        has_alpha = im.mode in ("RGBA", "LA") and dst.suffix.lower() in (".png", ".webp")
        if has_alpha:
            rgba = im.convert("RGBA")
            r, g, b, a = rgba.split()
        else:
            rgb = im.convert("RGB")
            r, g, b = rgb.split()
            a = None

        dr, dg, db = (random.randint(-delta, delta) for _ in range(3))
        if dr == 0 and dg == 0 and db == 0:
            dr = random.choice((-1, 1))

        r = r.point(_channel_lut(dr))
        g = g.point(_channel_lut(dg))
        b = b.point(_channel_lut(db))
        out = Image.merge("RGBA", (r, g, b, a)) if a is not None else Image.merge("RGB", (r, g, b))

        # 전역 밝기 보정에도 해시가 달라지도록 임의 좌표 픽셀 RGB 미세 조정
        w, h = out.size
        if w > 0 and h > 0 and pixel_nudges > 0:
            px = out.load()
            for _ in range(min(pixel_nudges, w * h)):
                x, y = random.randrange(w), random.randrange(h)
                cur = px[x, y]
                nr = max(0, min(255, cur[0] + random.choice((-2, -1, 1, 2))))
                ng = max(0, min(255, cur[1] + random.choice((-2, -1, 1, 2))))
                nb = max(0, min(255, cur[2] + random.choice((-2, -1, 1, 2))))
                px[x, y] = (nr, ng, nb, cur[3]) if len(cur) == 4 else (nr, ng, nb)

        ext = dst.suffix.lower()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if ext in (".jpg", ".jpeg"):
            out.convert("RGB").save(dst, "JPEG", quality=random.randint(85, 92), optimize=True)
        elif ext == ".webp":
            out.save(dst, "WEBP", quality=random.randint(85, 92))
        else:
            out.save(dst, "PNG", optimize=True)
    return dst


def mutate_dir(folder: Path, rgb_delta: int = 3) -> list[Path]:
    folder = Path(folder)
    targets = sorted(f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXT)
    return [mutate_image(f, f, rgb_delta=rgb_delta) for f in targets]


def main():
    ap = argparse.ArgumentParser(description="이미지 RGB 미세 변형")
    ap.add_argument("target", help="이미지 파일 또는 폴더 경로")
    ap.add_argument("--delta", type=int, default=3, help="채널별 최대 RGB 변화량 (기본 3)")
    args = ap.parse_args()
    p = Path(args.target)
    if p.is_dir():
        done = mutate_dir(p, rgb_delta=args.delta)
        print(f"변형 완료: {len(done)}장 ({p})")
    elif p.is_file():
        mutate_image(p, p, rgb_delta=args.delta)
        print(f"변형 완료: {p}")
    else:
        raise SystemExit(f"대상을 찾을 수 없습니다: {p}")


if __name__ == "__main__":
    main()
