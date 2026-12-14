# -*- coding: utf-8 -*-
"""
Video Cutter  -  유튜브 링크/로컬 영상 -> 구간 미리보기 -> 크롭 -> MP4/GIF

GUI
  py -3 Video_Cutter.py                       (또는 Video_Cutter.bat 더블클릭)
  - 위 칸에 유튜브 주소 붙여넣기 -> Enter. 주소에 t= 가 있으면 그 앞 10초~뒤 50초만 받습니다.
  - 아래 타임라인에서 시작/끝 손잡이를 끌거나 I / O 키. Space = 구간 반복 재생.
  - 화면 위 파란 사각형으로 크롭(빈 곳 드래그 = 새로 그리기, 더블클릭 = 전체).
  - 보스 이름을 고르면 그 보스의 저장 폴더가 자동으로 잡힙니다. 내보낸 파일은 클립보드에 복사됩니다.
  - 옵션 '속도 배율'을 켜면 x0.5 등으로 느리게/빠르게 내보내고, '배율표시'로 좌상단에 "x0.5 Speed"를 넣습니다.

CLI (대화로 요청할 때 Claude가 씀)
  py -3 Video_Cutter.py --url "https://youtu.be/ID" --start 1:23.5 --end 1:29 --boss 마르기트 --name 지연내려찍기 [--gif] [--crop last|none|x,y,w,h] [--mute] [--speed 0.5 [--speed-label]]
  py -3 Video_Cutter.py --url ... --start ... --end ... --gui     (그 구간을 잡아 둔 채로 GUI 열기)

필요: PyQt6(QtMultimedia 포함), imageio-ffmpeg(또는 PATH의 ffmpeg), 유튜브는 yt-dlp + JS 런타임(Node 22+ 또는 Deno)
"""
import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FROZEN = getattr(sys, "frozen", False)          # PyInstaller로 묶은 exe
HERE = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent   # 설정은 exe 옆
RES = Path(getattr(sys, "_MEIPASS", HERE))        # exe에 같이 묶은 ffmpeg·node
NOWIN = 0x08000000 if os.name == "nt" else 0
LOCAL = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "VideoCutter"


def documents_dir():
    """윈도우 '문서' 폴더 (다른 위치로 옮겨 둔 경우도 따라감)"""
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    return Path.home() / "Documents"


DEFAULT_CACHE = documents_dir() / "VideoCutter Cache" if FROZEN else HERE / "_vc_cache"   # exe 기본 캐시: 문서\VideoCutter Cache
YTDLP_EXE = LOCAL / "bin" / "yt-dlp.exe"         # exe가 자동으로 받아 최신으로 유지하는 공식 yt-dlp
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"


def _update_ytdlp_exe(dest):
    """공식 yt-dlp.exe 받기(없을 때) / 자체 업데이트 -U (있을 때). 성공하면 0"""
    import urllib.request
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        r = subprocess.run([str(dest), "-U"], capture_output=True, text=True, errors="replace", creationflags=NOWIN)
        print(r.stdout[-800:], r.stderr[-800:])
        if r.returncode == 0:
            return 0
    tmp = dest.with_suffix(".download")
    req = urllib.request.Request(YTDLP_URL, headers={"User-Agent": "VideoCutter"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f)
    v = subprocess.run([str(tmp), "--version"], capture_output=True, text=True, creationflags=NOWIN)
    if v.returncode:
        tmp.unlink(missing_ok=True)
        return 1
    os.replace(tmp, dest)
    print("yt-dlp", v.stdout.strip())
    return 0


def _ytdlp_server():
    """앱이 켜질 때 미리 띄워 두는 yt-dlp 상주 프로세스: 한 줄(JSON 인자 목록)을 받으면 yt-dlp를 돌리고 '@@VC_DONE@@ 코드'로 끝을 알림.
    매번 yt-dlp를 새로 띄우는 시간(파이썬 시작·불러오기)을 없앰"""
    import yt_dlp
    try:
        from yt_dlp.globals import IN_CLI
        IN_CLI.value = True
    except Exception:
        pass
    node = RES / "bin" / "node.exe"
    pre = ["--js-runtimes", f"node:{node}"] if FROZEN and node.exists() else []
    inp = sys.stdin if sys.stdin else open(0, "r", encoding="utf-8", errors="replace")
    sys.stdout.write("@@VC_READY@@\n")
    sys.stdout.flush()
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            args = json.loads(line)
        except ValueError:
            continue
        if pre and not any(str(a).startswith("--js-runtimes") for a in args):
            args = pre + args
        try:
            rc = yt_dlp._real_main(args)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
        except BaseException as e:            # noqa: BLE001 - 어떤 오류든 다음 요청은 받아야 함
            print("ERROR:", e)
            rc = 1
        sys.stderr.flush()
        sys.stdout.write(f"\n@@VC_DONE@@ {rc or 0}\n")
        sys.stdout.flush()
    return 0


if len(sys.argv) > 1 and sys.argv[1] == "--ytdlp-server":
    for _n in ("stdout", "stderr"):
        if getattr(sys, _n) is None:
            setattr(sys, _n, open(os.devnull, "w", encoding="utf-8"))
    sys.exit(_ytdlp_server())

if FROZEN and len(sys.argv) > 1 and sys.argv[1] in ("--yt-dlp", "--update-ytdlp"):
    # exe의 하위 프로세스 모드 (PyQt 불러오기 전에 바로 처리)
    for _n in ("stdout", "stderr"):
        if getattr(sys, _n) is None:
            setattr(sys, _n, open(os.devnull, "w", encoding="utf-8"))
    if sys.argv[1] == "--update-ytdlp":
        try:
            sys.exit(_update_ytdlp_exe(Path(sys.argv[2])))
        except Exception as _e:
            print("update failed:", _e)
            sys.exit(1)
    import yt_dlp
    _args = sys.argv[2:]
    _node = RES / "bin" / "node.exe"
    if _node.exists() and not any(x.startswith("--js-runtimes") for x in _args):
        _args = ["--js-runtimes", f"node:{_node}"] + _args      # 내장 node를 기본으로
    sys.exit(yt_dlp.main(_args))
SETTINGS = (LOCAL / "settings.json") if FROZEN else HERE / "video_cutter_settings.json"   # exe: 사용자 AppData (exe 옆엔 아무것도 안 만듦)
_OLD_SETTINGS = HERE / "video_cutter_settings.json"
if FROZEN and not SETTINGS.exists() and _OLD_SETTINGS.exists():    # 예전 exe가 옆에 만든 설정은 한 번 옮겨 옴
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        shutil.move(str(_OLD_SETTINGS), str(SETTINGS))
    except OSError:
        pass
CACHE = DEFAULT_CACHE
BIN = HERE / "_bin"
DEFAULT_OUT = documents_dir() / "VideoCutter Clips" if FROZEN else HERE / "clips"   # 보스 폴더를 안 정했을 때 저장 위치
VIDEO_EXT = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v")
WIN_BEFORE, WIN_AFTER = 10.0, 50.0       # 주소에 t= 가 있을 때 받는 범위
WIN_DEFAULT_LEN = 60.0                    # 받기 시작만 적었을 때 길이
LONG_VIDEO = 300.0                        # 스트리밍이 막혀 미리보기본을 받아야 할 때, 이보다 길면 구간만 받을지 물음
# 미리보기: 소리 있는 360p 합본(18)이 가장 빨리 열리고 이동도 빠름 (720p 영상 전용 스트림은 이동 약 2초).
# 저장은 따로 저장 화질로 받으므로 미리보기 화질은 360p면 충분 (사용자 기준 360p가 하한)
PREVIEW_FMT = ("18/b[height>=360][height<=480][acodec!=none][vcodec!=none][protocol^=http]"
               "/bv*[height<=720][vcodec^=avc1][protocol^=http]/b[protocol^=http]/b")
STREAM_RETRY = (0.8, 1.0, 1.2, 1.5, 1.5)   # 스트림 주소는 받은 직후 1~2초 막혀 있음 → 실패하면 이 간격(초)으로 다시 시도


# ============================================================ 공통 도구
def load_settings():
    d = {}
    if SETTINGS.exists():
        try:
            d = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        except Exception:
            d = {}
    d.setdefault("crop", [0, 0, 1, 1])
    d.setdefault("boss_dirs", {})
    d.setdefault("bosses", [])
    d.setdefault("last_boss", "")
    d.setdefault("last_dir", "")
    d.setdefault("height", "1080")
    d.setdefault("mute", True)
    d.setdefault("clips", {})          # 저장한 클립 경로 -> {boss, name, src, a, b}
    if d.get("v", 1) < 2:              # v2: MP4 소리 빼기를 기본값으로
        d["mute"], d["v"] = True, 2
    d.setdefault("preview_sound", False)
    d.setdefault("gif_fps", 12)
    d.setdefault("gif_w", 720)
    d.setdefault("copy_clip", True)
    d.setdefault("loop", True)
    d.setdefault("show_clips", False)
    d.setdefault("speed_on", False)
    d.setdefault("speed", 0.5)
    d.setdefault("speed_label", True)
    if d.get("cache_dir"):
        set_cache(d["cache_dir"])
    return d


def set_cache(path):
    global CACHE
    CACHE = Path(path)


def dir_size(path):
    try:
        return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())
    except OSError:
        return 0


def fmt_size(n):
    return f"{n / 1073741824:.1f}GB" if n >= 1073741824 else f"{n / 1048576:.0f}MB"


def save_settings(d):
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def remember_boss(st, boss, folder):
    boss = boss.strip()
    if folder:
        st["last_dir"] = str(folder)
    if not boss:
        return
    if folder:
        st["boss_dirs"][boss] = str(folder)
    st["bosses"] = [boss] + [b for b in st["bosses"] if b != boss][:29]
    st["last_boss"] = boss


def folder_for(st, boss):
    boss = (boss or "").strip()
    ld = st.get("last_dir")
    if ld and not Path(ld).exists():      # 지워진 폴더(임시 폴더 등)는 기본 위치로
        ld = ""
    return st["boss_dirs"].get(boss) or ld or str(DEFAULT_OUT)


def parse_t(v):
    """'83', '83.5', '1:23.5', '1:02:03', '1m23s', '83s' -> 초. 실패하면 None"""
    if v is None:
        return None
    v = str(v).strip().lower()
    if not v:
        return None
    v = v.replace("시간", "h").replace("분", "m").replace("초", "s")
    if re.fullmatch(r"\d+(\s+\d+(\.\d+)?){1,2}", v):          # '1 23' / '1 02 03' → 콜론처럼
        v = ":".join(v.split())
    v = re.sub(r"\s+", "", v)
    try:
        if ":" in v:
            parts = [float(x) for x in v.split(":")]
            if len(parts) > 3:
                return None
            t = 0.0
            for p in parts:
                t = t * 60 + p
            return t
        m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s?)?", v)
        if m and any(m.groups()):
            h, mi, s = m.groups()
            return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)
    except ValueError:
        return None
    return None


def fmt_t(t):
    t = max(0.0, float(t or 0))
    m = int(t // 60)
    s = t - m * 60
    if m >= 60:
        return f"{m // 60}:{m % 60:02d}:{s:05.2f}"
    return f"{m}:{s:05.2f}"


def same_video(a, b):
    """같은 영상인지 (t= 등 다른 인자는 무시)"""
    return bool(a and b) and (video_id(a) or a) == (video_id(b) or b)


def video_id(url):
    m = re.search(r"(?:youtu\.be/|[?&]v=|shorts/|embed/|live/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def url_time(url):
    """주소의 t= / start= 값(초)"""
    try:
        sp = urlsplit(url)
        q = parse_qs(sp.query)
        q.update(parse_qs(sp.fragment))
        for k in ("t", "start", "time_continue"):
            if k in q:
                return parse_t(q[k][0])
    except Exception:
        pass
    return None


def is_url(s):
    return bool(re.match(r"https?://", (s or "").strip()))


def safe(s, n=60):
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "")).strip("._")
    return s[:n]


def next_name(folder, stem, ext, numbered=True):
    """numbered: <stem>_01.ext, _02 ...  /  아니면 <stem>.ext, 같은 이름이 있을 때만 <stem>_02.ext ..."""
    folder = Path(folder)
    pat = re.compile(re.escape(stem) + r"_(\d+)\." + ext + "$", re.I)
    used = [int(m.group(1)) for f in (folder.iterdir() if folder.exists() else []) if (m := pat.match(f.name))]
    if not numbered:
        plain = folder / f"{stem}.{ext}"
        if not plain.exists() and not used:
            return plain
        used.append(1)
    n = max(used, default=0) + 1
    return folder / f"{stem}_{n:02d}.{ext}"


def ffmpeg_paths():
    """(ffmpeg 실행 파일, yt-dlp용 폴더). exe면 같이 묶은 것, 아니면 PATH 우선, 없으면 imageio-ffmpeg 바이너리를 _bin/ffmpeg(.exe)로 복사"""
    bff = RES / "bin" / "ffmpeg.exe"
    if FROZEN and bff.exists():
        return str(bff), str(bff.parent)
    sysff = shutil.which("ffmpeg")
    if sysff:
        return sysff, str(Path(sysff).parent)
    try:
        import imageio_ffmpeg
        src = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None, None
    BIN.mkdir(parents=True, exist_ok=True)
    dst = BIN / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755)
    return str(dst), str(BIN)


def js_runtime():
    """(이름, yt-dlp 인자). exe면 같이 묶은 node, 아니면 Deno가 기본, 없으면 Node 22+"""
    bnode = RES / "bin" / "node.exe"
    if FROZEN and bnode.exists():
        return "node (내장)", ["--js-runtimes", f"node:{bnode}"]
    if shutil.which("deno"):
        return "deno", []
    node = shutil.which("node")
    if node:
        try:
            v = subprocess.run([node, "--version"], capture_output=True, text=True, creationflags=NOWIN).stdout.strip()
            m = re.match(r"v(\d+)", v)
            if m and int(m.group(1)) >= 22:
                return f"node {v}", ["--js-runtimes", "node"]
        except OSError:
            pass
    return None, []


def has_ytdlp():
    return FROZEN or importlib.util.find_spec("yt_dlp") is not None


def ytdlp_cmd(args):
    """yt-dlp 실행 (프로그램, 인자). 파이썬이면 -m yt_dlp, exe면 자기 자신 --yt-dlp"""
    for ext in (HERE / "yt-dlp.exe", YTDLP_EXE):     # exe 옆에 둔 것 > 자동 업데이트본 > 내장
        if FROZEN and ext.exists():
            return str(ext), list(args)
    return sys.executable, (["--yt-dlp"] if FROZEN else ["-m", "yt_dlp"]) + list(args)


def probe(ff, path):
    r = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=NOWIN)
    t = r.stderr
    info = {"w": 0, "h": 0, "dur": 0.0, "fps": 30.0, "audio": "Audio:" in t}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    if m:
        info["dur"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", t)
    if m:
        info["w"], info["h"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"([\d.]+) fps", t)
    if m:
        info["fps"] = float(m.group(1)) or 30.0
    return info


def ytdlp_args(url, s, e, height, out_tmpl, ffdir, jsargs):
    h = int(height)
    fmt = (f"bv*[vcodec^=avc1][height<={h}]+ba[ext=m4a]/b[ext=mp4][height<={h}]"
           f"/bv*[height<={h}]+ba/b[height<={h}]/b")
    a = ["--no-playlist", "--newline", "--no-mtime", "--no-part", "-f", fmt,
         "--merge-output-format", "mp4", "-o", str(out_tmpl), *jsargs]
    if ffdir:
        a += ["--ffmpeg-location", ffdir]
    if s is not None:
        a += ["--download-sections", f"*{s:.2f}-{e:.2f}", "--force-keyframes-at-cuts"]
    a.append(url)
    return a


# 미리보기용 유튜브 접속 방식을 바꾸고 싶을 때만 지정 (예: "youtube:player_client=...").
# 12-10 회사 PC 실측: android_vr은 정보 확인은 빠르지만 그 주소를 재생기가 열 수 없음(범위 없는 요청에 403) → 기본 방식 사용
FAST_CLIENT = None


def info_args(url, fast=True):
    js, jsargs = js_runtime()
    extra = ["--extractor-args", FAST_CLIENT] if fast and FAST_CLIENT else []
    return ["--no-playlist", "--no-warnings", "-j", "-f", PREVIEW_FMT, *extra, *jsargs, url]


def cache_key(url, s, e, height):
    vid = video_id(url) or safe(url, 40)
    rng = "full" if s is None else f"{int(s * 100)}-{int(e * 100)}"
    return f"{vid}_{rng}_{height}"


def parse_speed(v):
    """'0.5' / 'x0.5' / '50%' -> 0.5. 범위 0.1~4, 잘못되면 None"""
    t = str(v or "").strip().lower().lstrip("x×").rstrip("x× ").strip()
    try:
        k = float(t[:-1]) / 100 if t.endswith("%") else float(t)
    except ValueError:
        return None
    return k if 0.1 <= k <= 4 else None


def speed_text(k):
    return f"x{k:g} Speed"


def atempo(k):
    """오디오 속도: 구형 ffmpeg도 되도록 0.5~2 단위로 나눠 이어 붙임"""
    parts = []
    while k < 0.5:
        parts.append(0.5)
        k /= 0.5
    while k > 2.0:
        parts.append(2.0)
        k /= 2.0
    return ",".join(f"atempo={x:.6g}" for x in parts + [k])


def export_args(src, s, dur, crop, out, kind, mute, has_audio, gif_fps=12, gif_w=720, speed=1.0, label=None, fps=30.0):
    """crop = (x,y,w,h) 픽셀 또는 None. speed = 재생 배율(0.5 = 느리게). label = 크롭 결과와 같은 크기의 투명 PNG(배율표시)"""
    speed = speed or 1.0
    a = ["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{s:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
    if label:
        a += ["-i", str(label)]
    vf = []
    if crop:
        x, y, w, h = crop
        vf.append(f"crop={w}:{h}:{x}:{y}")
    if speed != 1:
        vf.append(f"setpts=PTS/{speed:.6g}")
    g = "[0:v]" + (",".join(vf) or "null")
    if label:
        g += "[v0];[v0][1:v]overlay=0:0"
    if kind == "gif":
        g += f",fps={gif_fps}"
        if gif_w:
            g += f",scale='min({gif_w},iw)':-1:flags=lanczos"
        g += ",split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a[vout]"
        a += ["-filter_complex", g, "-map", "[vout]", "-loop", "0", str(out)]
        return a
    sound = has_audio and not mute
    if sound and speed != 1:
        g += f"[vout];[0:a:0]{atempo(speed)}[aout]"
    else:
        g += "[vout]"
    a += ["-filter_complex", g, "-map", "[vout]"]
    if sound:
        a += ["-map", "[aout]" if speed != 1 else "0:a:0"]
    if speed != 1:                      # 프레임 수를 원본 fps로 고정 (느리게 = 프레임 반복, 빠르게 = 솎기)
        a += ["-r", f"{fps or 30:.6g}"]
    a += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    a += ["-c:a", "aac", "-b:a", "192k"] if sound else ["-an"]
    a += ["-movflags", "+faststart", str(out)]
    return a


def out_size(crop, info):
    """오버레이(배율표시)를 그릴 프레임 크기 = 크롭 결과 크기"""
    return (crop[2], crop[3]) if crop else (int(info["w"]), int(info["h"]))


def make_label_png(text, w, h, path):
    """배율표시를 영상과 같은 크기의 투명 PNG로 (ffmpeg drawtext/폰트 의존 없이 Qt로 그림)"""
    from PyQt6.QtGui import QGuiApplication
    if QGuiApplication.instance() is None:          # CLI: 글꼴 렌더링에만 필요
        globals()["_qapp"] = QGuiApplication(sys.argv[:1])
    img = QImage(int(w), int(h), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    draw_speed_label(p, QRectF(0, 0, w, h), text)
    p.end()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), "PNG")
    return Path(path)


def crop_px(norm, vw, vh):
    """정규화 크롭(0~1) -> 짝수 픽셀 (x,y,w,h). 전체면 None"""
    nx, ny, nw, nh = norm
    if nx <= 0.001 and ny <= 0.001 and nw >= 0.999 and nh >= 0.999:
        return None
    x, y = int(nx * vw) // 2 * 2, int(ny * vh) // 2 * 2
    w, h = int(nw * vw) // 2 * 2, int(nh * vh) // 2 * 2
    w, h = max(16, min(w, vw - x)), max(16, min(h, vh - y))
    return x, y, w // 2 * 2, h // 2 * 2


def clean_cache(days=3):
    """days일 지난 캐시 파일 삭제 (썸네일 포함). (개수, 바이트)"""
    n = size = 0
    if not CACHE.exists():
        return n, size
    lim = time.time() - days * 86400
    for f in CACHE.rglob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < lim:
                sz = f.stat().st_size
                f.unlink()
                n, size = n + 1, size + sz
        except OSError:
            pass
    return n, size


# ============================================================ CLI (화면 없이 바로 만들기)
def run_cli(a):
    st = load_settings()
    ff, ffdir = ffmpeg_paths()
    if not ff:
        sys.exit("ffmpeg 없음: py -3 -m pip install imageio-ffmpeg")
    s, e = parse_t(a.start), parse_t(a.end)
    if s is None or e is None or e <= s:
        sys.exit("--start / --end 를 확인하세요 (끝 > 시작)")
    CACHE.mkdir(parents=True, exist_ok=True)
    if a.url:
        if not has_ytdlp():
            sys.exit("yt-dlp 없음: py -3 -m pip install -U \"yt-dlp[default]\" yt-dlp-ejs")
        js, jsargs = js_runtime()
        key = cache_key(a.url, s, e, a.height)
        src = CACHE / f"{key}.mp4"
        if not src.exists():
            prog, args = ytdlp_cmd(ytdlp_args(a.url, s, e, a.height, CACHE / f"{key}.%(ext)s", ffdir, jsargs))
            r = subprocess.run([prog, *args], creationflags=NOWIN)
            if r.returncode or not src.exists():
                sys.exit("다운로드 실패" + ("" if js else " (JS 런타임 없음: winget install DenoLand.Deno)"))
        t0, dur = 0.0, e - s
    else:
        src, t0, dur = Path(a.file), s, e - s
    info = probe(ff, src)
    if a.crop == "last":
        norm = st["crop"]
    elif a.crop in ("none", "", None):
        norm = [0, 0, 1, 1]
    else:
        v = [float(x) for x in a.crop.split(",")]
        norm = v if max(v) <= 1 else [v[0] / info["w"], v[1] / info["h"], v[2] / info["w"], v[3] / info["h"]]
    crop = crop_px(norm, info["w"], info["h"])
    speed = 1.0
    if a.speed not in (None, ""):
        speed = parse_speed(a.speed)
        if speed is None:
            sys.exit("--speed 는 0.1~4 사이 (예: 0.5, x0.25, 50%)")
    label = None
    if a.speed_label and speed != 1:
        w, h = out_size(crop, info)
        label = make_label_png(speed_text(speed), w, h, CACHE / f"label_{w}x{h}_{speed:g}.png")
    out_dir = Path(a.out_dir or folder_for(st, a.boss))
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "_".join(x for x in (safe(a.boss), safe(a.name)) if x) or "clip"
    outs = []
    for kind in (["mp4"] + (["gif"] if a.gif else [])):
        out = next_name(out_dir, stem, kind, numbered=not safe(a.name))
        r = subprocess.run([ff, *export_args(src, t0, min(dur, info["dur"] - t0 if info["dur"] else dur), crop, out,
                                             kind, a.mute, info["audio"], st["gif_fps"], st["gif_w"],
                                             speed, label, info["fps"])])
        if r.returncode:
            sys.exit(f"{kind} 변환 실패")
        outs.append(out)
    remember_boss(st, a.boss or "", out_dir)
    save_settings(st)
    for o in outs:
        print("OUT:", o, f"{o.stat().st_size / 1048576:.1f}MB")


# ============================================================ GUI
from PyQt6.QtCore import (QFileSystemWatcher, QMimeData, QPoint, QPointF, QProcess, QRect, QRectF, QSize, Qt,  # noqa: E402
                          QTimer, QUrl, pyqtSignal, QObject, QEvent)
from PyQt6.QtGui import (QAction, QBrush, QColor, QDesktopServices, QFont, QFontMetricsF, QIcon, QImage, QKeySequence, QLinearGradient, QMovie,  # noqa: E402
                         QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QShortcut)
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,  # noqa: E402
                             QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                             QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget,
                             QStatusBar, QToolButton, QVBoxLayout, QWidget, QMessageBox, QScrollArea)

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
    HAS_MM = True
except ImportError:
    HAS_MM = False

# ---------------- 디자인 토큰
BG, PANEL, PANEL2, LINE = "#121316", "#1a1b1f", "#222328", "#2b2d33"
TEXT, MUTED, DIM = "#e7e8eb", "#8b8f99", "#5d616b"
ACCENT, ACCENT_H = "#4f8cff", "#6b9fff"
C_IN, C_OUT, C_OK, C_ERR, C_WARN = "#35c98b", "#ff8b5e", "#4fd18b", "#ff6b6b", "#ffc861"
HANDLE = 10

QSS = f"""
* {{ font-family: "Segoe UI", "Malgun Gothic", "Noto Sans KR", sans-serif; font-size: 12px; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QFrame#panel {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 10px; }}
QFrame#sep {{ background: {LINE}; max-height: 1px; min-height: 1px; border: none; }}
QLabel {{ background: transparent; }}
QLabel#sec {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 0.8px; }}
QLabel#mut {{ color: {MUTED}; }}
QLabel#dim {{ color: {DIM}; font-size: 11px; }}
QLabel#brand {{ font-size: 13px; font-weight: 700; }}
QLabel#tc {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 20px; font-weight: 600; color: {TEXT}; }}
QLineEdit#tcNow {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 20px; font-weight: 600; color: {TEXT};
    background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 1px 4px; }}
QLineEdit#tcNow:hover {{ border-color: {LINE}; }}
QLineEdit#tcNow:focus {{ background: #0f1013; border-color: {ACCENT}; }}
QLabel#tcs {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 12px; color: {MUTED}; }}
QLabel#big {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 18px; font-weight: 600; }}
QLabel#qwarn {{ background: #3a2f17; color: {C_WARN}; border: 1px solid #5a4620; border-radius: 4px; padding: 1px 7px; font-size: 11px; font-weight: 600; }}
QLabel#qok {{ color: {MUTED}; font-size: 11px; }}
QLabel#badge {{ background: #26324a; color: #9fc0ff; border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 700; }}
QLabel#tagIn {{ color: {C_IN}; font-weight: 700; }}
QLabel#tagOut {{ color: {C_OUT}; font-weight: 700; }}
QPushButton {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 7px; padding: 7px 12px; }}
QPushButton:hover {{ background: #2a2c32; border-color: #3a3d46; }}
QPushButton:pressed {{ background: #1c1d21; }}
QPushButton:disabled {{ color: {DIM}; background: #1b1c20; }}
QPushButton[primary="true"] {{ background: {ACCENT}; border-color: {ACCENT}; color: white; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {ACCENT_H}; border-color: {ACCENT_H}; }}
QPushButton[primary="true"]:pressed {{ background: #3f78e6; }}
QPushButton[primary="true"]:disabled {{ background: #2a3550; border-color: #2a3550; color: #7d8aa8; }}
QPushButton[big="true"] {{ padding: 10px 12px; font-size: 13px; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 7px; padding: 5px; }}
QToolButton:hover {{ background: #2a2c32; }}
QToolButton:pressed {{ background: #1c1d21; }}
QToolButton:checked {{ background: #24314b; border-color: #2f4166; }}
QToolButton#play {{ background: {ACCENT}; border-radius: 19px; }}
QToolButton#play:hover {{ background: {ACCENT_H}; }}
QLineEdit, QComboBox, QSpinBox {{ background: #0f1013; border: 1px solid {LINE}; border-radius: 7px; padding: 6px 8px;
    selection-background-color: {ACCENT}; }}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{ border-color: #3a3d46; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QLineEdit#url {{ padding: 8px 10px; font-size: 13px; }}
QLineEdit#tcEdit {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 13px; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {LINE}; selection-background-color: #2f4166; outline: none; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}
QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid #6a6e7a; background: #0f1013; }}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url(%CHECK%); }}
QMessageBox {{ background: {PANEL}; }}
QMessageBox QLabel {{ color: {TEXT}; background: transparent; font-size: 13px; }}
QMessageBox QPushButton {{ min-width: 96px; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {LINE}; }}
QStatusBar::item {{ border: none; }}
QProgressBar {{ background: #0f1013; border: none; border-radius: 3px; max-height: 6px; min-width: 160px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QSplitter::handle {{ background: {BG}; }}
QSplitter::handle:hover {{ background: #24262c; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ padding: 6px; border-radius: 8px; margin: 1px 0; }}
QListWidget::item:hover {{ background: #24262b; }}
QListWidget::item:selected {{ background: #24314b; }}
QSlider::groove:horizontal {{ height: 4px; background: #33363d; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: white; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: #34373e; border-radius: 4px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; }}
QScrollBar::handle:horizontal {{ background: #34373e; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QToolTip {{ background: #2a2c32; color: {TEXT}; border: 1px solid #3a3d46; padding: 5px 8px; border-radius: 6px; }}
QMenu {{ background: {PANEL2}; border: 1px solid {LINE}; padding: 4px; border-radius: 8px; }}
QMenu::item {{ padding: 6px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: #2f4166; }}
"""


# ---------------- 배율표시 (내보내기 PNG와 미리보기가 같은 함수로 그림)
def draw_speed_label(p, r, text):
    """r(영상 영역) 좌상단에 크고 흰 세리프 굵은 글씨. 크기는 영역 높이(세로로 긴 크롭이면 폭) 기준"""
    base = min(r.height(), r.width() * 9 / 16)
    px = max(12.0, base * 0.075)
    f = QFont()
    f.setFamilies(["Times New Roman", "Georgia", "DejaVu Serif", "serif"])
    f.setStyleHint(QFont.StyleHint.Serif)
    f.setPixelSize(round(px))
    f.setBold(True)
    fm = QFontMetricsF(f)
    path = QPainterPath()
    path.addText(QPointF(r.x() + px * 0.3, r.y() + px * 0.15 + fm.ascent()), f, text)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setClipRect(r)
    p.setPen(Qt.PenStyle.NoPen)
    sh = max(1.0, px * 0.05)
    p.fillPath(path.translated(sh, sh), QColor(0, 0, 0, 150))    # 밝은 장면에서도 읽히게 옅은 그림자
    p.fillPath(path, QColor("white"))
    p.restore()


# ---------------- 아이콘 (폰트에 의존하지 않도록 직접 그림)
def win_frame(w):
    """Windows 제목 표시줄·테두리를 앱 색에 맞춤 (Win11: 제목줄 색/테두리/글자색, Win10: 어두운 모드만)"""
    if os.name != "nt":
        return
    try:
        import ctypes
        hwnd = ctypes.c_void_p(int(w.winId()))
        dwm = ctypes.windll.dwmapi

        def put(attr, val):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        def ref(hexcol):
            c = QColor(hexcol)
            return c.red() | (c.green() << 8) | (c.blue() << 16)
        put(20, 1)                 # DWMWA_USE_IMMERSIVE_DARK_MODE
        put(19, 1)                 # 예전 Win10 빌드용 같은 값
        put(35, ref(BG))           # DWMWA_CAPTION_COLOR = 앱 배경
        put(34, ref(LINE))         # DWMWA_BORDER_COLOR = 패널 선
        put(36, ref(TEXT))         # DWMWA_TEXT_COLOR
    except Exception:
        pass


class FrameStyler(QObject):
    """새로 뜨는 모든 창(메인·안내창·단축키 창)에 win_frame 적용"""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() \
                and not obj.property("_vc_framed"):
            obj.setProperty("_vc_framed", True)
            win_frame(obj)
        return False


class TimeEdit(QLineEdit):
    """현재 시간 표시 겸 입력칸: 평소엔 재생 위치를 보여 주고, 클릭해서 시간을 적고 Enter → jump(초)"""

    def __init__(self, jump):
        super().__init__("0:00.00")
        self.setObjectName("tcNow")
        self.jump = jump
        self.shown = "0:00.00"
        self.setToolTip("시간을 적고 Enter → 그 지점으로 이동 + 주변을 구간으로 (T)\n예: 1:23 · 83 · 1분23초 · 1 23")
        self.returnPressed.connect(self.go)

    def setText(self, t):
        self.shown = t
        if not self.hasFocus():            # 적는 중에는 재생 위치로 덮어쓰지 않음
            super().setText(t)

    def go(self):
        t = parse_t(self.text())
        self.clearFocus()
        if t is None:
            super().setText(self.shown)
            return self.jump(None)
        self.jump(t)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        super().setText(self.shown)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.clearFocus()
            return
        super().keyPressEvent(e)


class ResizeWatch(QObject):
    """위젯 크기가 바뀔 때 fn(너비) 호출"""

    def __init__(self, w, fn):
        super().__init__(w)
        self.fn = fn
        w.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Resize:
            self.fn(obj.width())
        return False


def check_png():
    """체크박스용 흰 체크 표시 PNG (QSS image: url 에 씀)"""
    import tempfile
    path = Path(tempfile.gettempdir()) / "video_cutter_check.png"
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("white"), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    path_ = QPainterPath()
    path_.moveTo(7, 16.5)
    path_.lineTo(13, 22.5)
    path_.lineTo(25, 9.5)
    p.drawPath(path_)
    p.end()
    pm.save(str(path), "PNG")
    return path.as_posix()


def icon(name, color=TEXT, size=20):
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size * 2 / 24, size * 2 / 24)       # 24x24 좌표계
    col = QColor(color)
    pen = QPen(col, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(col)

    def tri(x, y, w, h, left=False):
        pts = [QPointF(x + w, y), QPointF(x, y + h / 2), QPointF(x + w, y + h)] if left else \
              [QPointF(x, y), QPointF(x + w, y + h / 2), QPointF(x, y + h)]
        p.drawPolygon(QPolygonF(pts))

    def bar(x, y, w, h):
        p.drawRoundedRect(QRectF(x, y, w, h), 1, 1)

    if name == "play":
        tri(8, 5, 11, 14)
    elif name == "pause":
        bar(7, 5, 3.5, 14)
        bar(13.5, 5, 3.5, 14)
    elif name == "frame_prev":
        bar(6, 6, 2.2, 12)
        tri(9.5, 6, 9, 12, left=True)
    elif name == "frame_next":
        tri(5.5, 6, 9, 12)
        bar(15.8, 6, 2.2, 12)
    elif name == "back":
        tri(3, 7, 9, 10, left=True)
        tri(11, 7, 9, 10, left=True)
    elif name == "fwd":
        tri(4, 7, 9, 10)
        tri(12, 7, 9, 10)
    elif name in ("to_in", "to_out"):
        c = QColor(C_IN if name == "to_in" else C_OUT)
        p.setBrush(c)
        if name == "to_in":
            bar(5, 5, 2.2, 14)
            tri(9, 6, 9, 12, left=True)
        else:
            tri(6, 6, 9, 12)
            bar(16.8, 5, 2.2, 14)
    elif name in ("mark_in", "mark_out"):
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(C_IN if name == "mark_in" else C_OUT), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        path = QPainterPath()
        if name == "mark_in":
            path.moveTo(15, 5); path.lineTo(9, 5); path.lineTo(9, 19); path.lineTo(15, 19)
        else:
            path.moveTo(9, 5); path.lineTo(15, 5); path.lineTo(15, 19); path.lineTo(9, 19)
        p.drawPath(path)
    elif name == "loop":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawArc(QRectF(4, 6, 16, 12), 30 * 16, 150 * 16)
        p.drawArc(QRectF(4, 6, 16, 12), 210 * 16, 150 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        tri(16.5, 3.5, 4.5, 5)
        tri(3, 15.5, 4.5, 5, left=True)
    elif name in ("sound", "mute"):
        p.drawPolygon(QPolygonF([QPointF(4, 9.5), QPointF(8, 9.5), QPointF(13, 5), QPointF(13, 19), QPointF(8, 14.5), QPointF(4, 14.5)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        if name == "sound":
            p.drawArc(QRectF(11, 8, 6, 8), -60 * 16, 120 * 16)
            p.drawArc(QRectF(11, 5, 10, 14), -60 * 16, 120 * 16)
        else:
            p.drawLine(QPointF(16, 9), QPointF(21, 15))
            p.drawLine(QPointF(21, 9), QPointF(16, 15))
    elif name == "folder":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(3, 7); path.lineTo(9, 7); path.lineTo(11, 9); path.lineTo(21, 9); path.lineTo(21, 18); path.lineTo(3, 18)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "link":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(3, 9, 10, 6), 3, 3)
        p.drawRoundedRect(QRectF(11, 9, 10, 6), 3, 3)
    elif name == "clips":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        for y in (9, 12, 15):
            p.drawPoint(QPointF(6.5, y))
            p.drawPoint(QPointF(17.5, y))
        p.drawLine(QPointF(9.5, 5), QPointF(9.5, 19))
        p.drawLine(QPointF(14.5, 5), QPointF(14.5, 19))
    elif name == "help":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawEllipse(QRectF(3, 3, 18, 18))
        f = QFont("Segoe UI", 9)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(3, 3, 18, 18), Qt.AlignmentFlag.AlignCenter, "?")
    elif name == "crop":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawLine(QPointF(7, 3), QPointF(7, 17)); p.drawLine(QPointF(7, 17), QPointF(21, 17))
        p.drawLine(QPointF(3, 7), QPointF(17, 7)); p.drawLine(QPointF(17, 7), QPointF(17, 21))
    elif name == "close":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawLine(QPointF(7, 7), QPointF(17, 17)); p.drawLine(QPointF(17, 7), QPointF(7, 17))
    elif name == "copy":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(8, 8, 12, 12), 2, 2)
        p.drawPolyline(QPolygonF([QPointF(5, 15), QPointF(4, 15), QPointF(4, 4), QPointF(15, 4), QPointF(15, 5)]))
    elif name == "external":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(11, 5), QPointF(5, 5), QPointF(5, 19), QPointF(19, 19), QPointF(19, 13)]))
        p.drawLine(QPointF(12, 12), QPointF(20, 4)); p.drawPolyline(QPolygonF([QPointF(14, 4), QPointF(20, 4), QPointF(20, 10)]))
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def tbtn(ico, slot, tip="", checkable=False, size=20, color=TEXT):
    b = QToolButton()
    b.setIcon(icon(ico, color, size))
    b.setIconSize(QSize(size, size))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCheckable(checkable)
    if tip:
        b.setToolTip(tip)
    if slot:
        (b.toggled if checkable else b.clicked).connect(slot)
    return b


def btn(text, slot, tip="", primary=False, big=False, ico=None):
    b = QPushButton(text)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        b.setProperty("primary", True)
    if big:
        b.setProperty("big", True)
    if ico:
        b.setIcon(icon(ico, "white" if primary else TEXT, 16))
        b.setIconSize(QSize(16, 16))
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def lab(text="", name=None):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    return w


def panel():
    f = QFrame()
    f.setObjectName("panel")
    return f


def sep():
    f = QFrame()
    f.setObjectName("sep")
    return f


class LoadBar(QWidget):
    """진행률만큼 차오르는 바. 채워진 부분 안에서 빛이 흘러 '움직이는 느낌'을 줌.
    실제 %가 있으면 그 값, 없으면 예상 시간으로 천천히 차오름(끝까지 차지는 않음)"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(220, 8)
        self.val = 0.0          # 화면에 보이는 값 (부드럽게 따라감)
        self.target = 0.0
        self.phase = 0.0
        self.t = QTimer(self)
        self.t.timeout.connect(self.tick)

    def start(self):
        self.val = self.target = 0.0
        self.show()
        self.t.start(30)

    def set_target(self, v):
        self.target = max(self.target, min(1.0, v))   # 뒤로 가지 않음

    def finish(self):
        self.set_target(1.0)
        QTimer.singleShot(650, self.stop)

    def stop(self):
        self.t.stop()
        self.hide()

    def tick(self):
        self.val += (self.target - self.val) * 0.18
        self.phase = (self.phase + 0.022) % 1.0
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0f1013"))
        p.drawRoundedRect(r, 4, 4)
        w = max(8.0, r.width() * self.val)
        fill = QRectF(0, 0, w, r.height())
        p.setBrush(QColor(ACCENT))
        p.drawRoundedRect(fill, 4, 4)
        # 채워진 부분 안에서 흐르는 빛
        x = -60 + (w + 120) * self.phase
        g = QLinearGradient(x - 50, 0, x + 50, 0)
        g.setColorAt(0, QColor(255, 255, 255, 0))
        g.setColorAt(0.5, QColor(255, 255, 255, 120))
        g.setColorAt(1, QColor(255, 255, 255, 0))
        p.setClipRect(fill)
        p.setBrush(QBrush(g))
        p.drawRoundedRect(fill, 4, 4)


# ---------------- yt-dlp 정보 확인 (상주 프로세스 / 새 프로세스)
class InfoJob(QObject):
    """yt-dlp -j 한 건. QProcess처럼 finished(code, status)·kill()을 제공 (취소·대기 코드를 같이 쓰려고)"""
    finished = pyqtSignal(int, int)

    def __init__(self, parent, via):
        super().__init__(parent)
        self.via, self.lines, self.over, self.server, self.proc = via, [], False, None, None

    def finish(self, code):
        if not self.over:
            self.over = True
            self.finished.emit(int(code), 0)

    def kill(self):
        self.over = True
        if self.proc:
            self.proc.kill()
        if self.server and self.server.job is self:
            self.server.restart()


def proc_info_job(args, parent):
    job = InfoJob(parent, "proc")
    p = QProcess(job)
    p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    buf = []
    p.readyReadStandardOutput.connect(lambda: buf.append(bytes(p.readAllStandardOutput()).decode("utf-8", "replace")))

    def fin(code, _s):
        job.lines += [ln.strip() for ln in "".join(buf).splitlines() if ln.strip()]
        job.finish(code)
    p.finished.connect(fin)
    job.proc = p
    p.start(*ytdlp_cmd(args))
    return job


class YtdlpServer(QObject):
    """앱과 함께 미리 띄워 두는 yt-dlp (--ytdlp-server). 주소만 넘기면 바로 정보 확인 시작"""

    def __init__(self, parent):
        super().__init__(parent)
        self.p, self.ready, self.job, self.buf, self.fails = None, False, None, "", 0

    def start(self):
        if self.p or self.fails >= 3:
            return
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.readyReadStandardOutput.connect(self._out)
        p.finished.connect(self._ended)
        self.p, self.ready, self.buf = p, False, ""
        p.start(sys.executable, ["--ytdlp-server"] if FROZEN else [str(Path(__file__).resolve()), "--ytdlp-server"])

    def _out(self):
        if not self.p:
            return
        self.buf += bytes(self.p.readAllStandardOutput()).decode("utf-8", "replace")
        *lines, self.buf = self.buf.split("\n")
        for ln in lines:
            s = ln.strip()
            if s == "@@VC_READY@@":
                self.ready = True
            elif s.startswith("@@VC_DONE@@"):
                job, self.job = self.job, None
                parts = s.split()
                if job:
                    job.finish(int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 1)
            elif s and self.job:
                self.job.lines.append(s)

    def _ended(self, *_):
        job, self.job, self.p, self.ready = self.job, None, None, False
        self.fails += 1
        if job:
            job.finish(1)
        QTimer.singleShot(1000, self.start)

    def restart(self):
        p, self.p, self.ready, self.job = self.p, None, False, None
        if p:
            p.finished.disconnect()
            p.kill()
        QTimer.singleShot(300, self.start)

    def stop(self):
        p, self.p, self.ready = self.p, None, False
        if p:
            p.finished.disconnect()
            p.kill()
            p.waitForFinished(1000)

    def request(self, args, parent):
        if not (self.p and self.ready and self.job is None):
            return None
        job = InfoJob(parent, "server")
        job.server, self.job = self, job
        self.p.write((json.dumps(args) + "\n").encode("utf-8"))
        return job


def probe_stream(url, headers, flag, limit=6.0):
    """스트림 주소가 열렸는지(403이 풀렸는지) 0.3초 간격으로 1바이트 요청해 확인 → flag['ok']=True"""
    import urllib.error
    import urllib.request
    t0 = time.time()
    flag["blocked"] = True                # 끝까지 403이면 True로 남음 → 재생기 재시도 없이 바로 대체 경로
    h = {k: v for k, v in (headers or {}).items() if k.lower() in ("user-agent", "accept", "accept-language", "origin", "referer")}
    while time.time() - t0 < limit and not flag.get("stop"):
        try:
            req = urllib.request.Request(url, headers={**h, "Range": "bytes=0-"})   # 재생기처럼 끝이 열린 범위로 확인
            with urllib.request.urlopen(req, timeout=3) as r:
                r.read(1)
                flag["blocked"] = False
                break
        except urllib.error.HTTPError as e:
            if e.code != 403:
                flag["blocked"] = False
                break
        except Exception:             # noqa: BLE001 - 네트워크 문제면 플레이어에게 맡김
            flag["blocked"] = False
            break
        time.sleep(0.3)
    flag["t"] = time.time() - t0
    flag["ok"] = True


# ---------------- 뷰어
class CropOverlay(QWidget):
    changed = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.bounds = QRect(0, 0, 10, 10)
        self.crop = QRect(self.bounds)
        self.mode, self.p0, self.r0 = None, QPoint(), QRect()
        self.hover = None
        self.label = ""          # 배율표시 미리보기 (내보낼 때와 같은 위치·크기)

    def norm(self):
        b, c = self.bounds, self.crop
        if b.width() <= 0 or b.height() <= 0:
            return [0, 0, 1, 1]
        return [(c.x() - b.x()) / b.width(), (c.y() - b.y()) / b.height(), c.width() / b.width(), c.height() / b.height()]

    def set_norm(self, n):
        b = self.bounds
        x, y, w, h = n
        r = QRect(round(b.x() + x * b.width()), round(b.y() + y * b.height()), round(w * b.width()), round(h * b.height()))
        r = r.intersected(b)
        self.crop = r if r.width() >= 16 and r.height() >= 16 else QRect(b)
        self.update()
        self.changed.emit()

    def set_bounds(self, r):
        n = self.norm()
        self.bounds = QRect(r)
        self.set_norm(n)

    def is_full(self):
        n = self.norm()
        return n[0] <= 0.002 and n[1] <= 0.002 and n[2] >= 0.998 and n[3] >= 0.998

    def handles(self):
        c, s = self.crop, HANDLE
        l, t, r, b = c.x(), c.y(), c.x() + c.width(), c.y() + c.height()
        cx, cy = (l + r) // 2, (t + b) // 2
        pts = {"tl": (l, t), "tr": (r, t), "bl": (l, b), "br": (r, b), "tm": (cx, t), "bm": (cx, b), "lm": (l, cy), "rm": (r, cy)}
        return {k: QRect(x - s, y - s, s * 2, s * 2) for k, (x, y) in pts.items()}   # 잡기 쉬운 넓은 판정

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c, b = self.crop, self.bounds
        full = self.is_full()
        if not full:
            outer = QPainterPath()
            outer.addRect(QRectF(b))
            inner = QPainterPath()
            inner.addRect(QRectF(c))
            p.fillPath(outer.subtracted(inner), QColor(0, 0, 0, 150))
        if self.label:
            draw_speed_label(p, QRectF(c), self.label)
        active = self.mode is not None or self.hover is not None
        if True:   # 전체 화면이어도 크롭 테두리·손잡이는 항상 보이게
            if active:
                p.setPen(QPen(QColor(255, 255, 255, 40), 1))
                for i in (1, 2):
                    x = c.x() + c.width() * i / 3
                    y = c.y() + c.height() * i / 3
                    p.drawLine(QPointF(x, c.y()), QPointF(x, c.y() + c.height()))
                    p.drawLine(QPointF(c.x(), y), QPointF(c.x() + c.width(), y))
            p.setPen(QPen(QColor(ACCENT), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(c).adjusted(0.5, 0.5, -0.5, -0.5))
            # 모서리 브래킷 + 변 중앙 바
            p.setPen(QPen(QColor("white"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            L = 14
            l, t, r, bo = c.x() + 1, c.y() + 1, c.x() + c.width() - 1, c.y() + c.height() - 1
            for (x, y, dx, dy) in ((l, t, 1, 1), (r, t, -1, 1), (l, bo, 1, -1), (r, bo, -1, -1)):
                p.drawLine(QPointF(x, y), QPointF(x + dx * L, y))
                p.drawLine(QPointF(x, y), QPointF(x, y + dy * L))
            cx, cy = (l + r) / 2, (t + bo) / 2
            p.drawLine(QPointF(cx - 8, t), QPointF(cx + 8, t))
            p.drawLine(QPointF(cx - 8, bo), QPointF(cx + 8, bo))
            p.drawLine(QPointF(l, cy - 8), QPointF(l, cy + 8))
            p.drawLine(QPointF(r, cy - 8), QPointF(r, cy + 8))

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        self.p0, self.r0 = pos, QRect(self.crop)
        for k, r in self.handles().items():
            if r.contains(pos):
                self.mode = k
                return
        if self.crop.contains(pos) and not self.is_full():
            self.mode = "move"
        elif self.bounds.contains(pos):
            self.mode = "new"

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if not self.mode:
            cur, hv = (Qt.CursorShape.CrossCursor if self.bounds.contains(pos) else Qt.CursorShape.ArrowCursor), None
            for k, r in self.handles().items():
                if r.contains(pos):
                    hv = k
                    cur = {"tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                           "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
                           "tm": Qt.CursorShape.SizeVerCursor, "bm": Qt.CursorShape.SizeVerCursor}.get(k, Qt.CursorShape.SizeHorCursor)
                    break
            else:
                if self.crop.contains(pos) and not self.is_full():
                    cur, hv = Qt.CursorShape.SizeAllCursor, "move"
            self.setCursor(cur)
            if hv != self.hover:
                self.hover = hv
                self.update()
            return
        b, d, r0 = self.bounds, pos - self.p0, self.r0
        bl, bt, br, bb = b.x(), b.y(), b.x() + b.width(), b.y() + b.height()
        if self.mode == "move":
            x = min(max(r0.x() + d.x(), bl), br - r0.width())
            y = min(max(r0.y() + d.y(), bt), bb - r0.height())
            r = QRect(x, y, r0.width(), r0.height())
        elif self.mode == "new":
            l, t = min(self.p0.x(), pos.x()), min(self.p0.y(), pos.y())
            rr, bo = max(self.p0.x(), pos.x()), max(self.p0.y(), pos.y())
            r = QRect(max(l, bl), max(t, bt), min(rr, br) - max(l, bl), min(bo, bb) - max(t, bt))
            if r.width() < 16 or r.height() < 16:
                return
        else:
            l, t, rr, bo = r0.x(), r0.y(), r0.x() + r0.width(), r0.y() + r0.height()
            if self.mode in ("tl", "bl", "lm"):
                l = min(max(l + d.x(), bl), rr - 16)
            if self.mode in ("tr", "br", "rm"):
                rr = max(min(rr + d.x(), br), l + 16)
            if self.mode in ("tl", "tr", "tm"):
                t = min(max(t + d.y(), bt), bo - 16)
            if self.mode in ("bl", "br", "bm"):
                bo = max(min(bo + d.y(), bb), t + 16)
            r = QRect(l, t, rr - l, bo - t)
        self.crop = r
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, _):
        self.mode = None
        self.update()

    def mouseDoubleClickEvent(self, _):
        self.crop = QRect(self.bounds)
        self.update()
        self.changed.emit()


class VideoView(QWidget):
    """프레임을 레터박스 안에 그리고 그 위에 크롭 오버레이. 창 크기에 맞춰 늘어남"""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(340, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.img = None
        self.vsize = None
        self.rect_ = QRect()
        self.overlay = CropOverlay(self)
        self.overlay.hide()

    def set_video_size(self, w, h):
        if w > 0 and h > 0:
            self.vsize = (w, h)
            self.relayout()
            self.overlay.show()

    def relayout(self):
        self.overlay.setGeometry(0, 0, self.width(), self.height())
        if not self.vsize:
            return
        w, h = self.vsize
        k = min(self.width() / w, self.height() / h)
        dw, dh = round(w * k), round(h * k)
        self.rect_ = QRect((self.width() - dw) // 2, (self.height() - dh) // 2, dw, dh)
        self.overlay.set_bounds(self.rect_)

    def resizeEvent(self, e):
        self.relayout()
        super().resizeEvent(e)

    def show_image(self, img):
        self.img = img
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#0b0c0e"))
        if self.img is None:
            cx, cy = self.width() / 2, self.height() / 2
            p.setPen(QPen(QColor("#2e3138"), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(cx - 210, cy - 80, 420, 160), 14, 14)
            p.drawPixmap(int(cx - 18), int(cy - 52), icon("link", MUTED, 36).pixmap(36, 36))
            f = QFont(self.font())
            f.setPointSize(11)
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(TEXT))
            p.drawText(QRectF(cx - 210, cy - 8, 420, 24), Qt.AlignmentFlag.AlignCenter, "유튜브 주소를 붙여넣으세요  (Ctrl+V)")
            f.setBold(False)
            f.setPointSize(9)
            p.setFont(f)
            p.setPen(QColor(MUTED))
            p.drawText(QRectF(cx - 210, cy + 18, 420, 20), Qt.AlignmentFlag.AlignCenter, "또는 영상 파일 · 주소를 여기로 끌어다 놓기")
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(self.rect_), self.img)


class Timeline(QWidget):
    """눈금자 + 구간(In/Out) + 재생헤드. 휠 = 확대/축소, Shift+휠 = 좌우 이동. 단위 ms"""
    seek = pyqtSignal(int)
    rangeChanged = pyqtSignal(int, int)
    M = 14
    STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600]

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(78)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dur, self.pos, self.a, self.b, self.drag = 1, 0, 0, 1, None
        self.offset = 0.0          # 구간만 불러온 경우: 눈금에 원본 시간 표시
        self.v0, self.v1 = 0, 1
        self.hx = None

    # 보기 범위
    def set_dur(self, d):
        self.dur = max(1, int(d))
        self.v0, self.v1 = 0, self.dur
        self.update()

    def fit_all(self):
        self.v0, self.v1 = 0, self.dur
        self.update()

    def fit_range(self):
        span = max(self.b - self.a, 500)
        m = max(span * 0.35, 1000)
        self.set_view(self.a - m, self.b + m)

    def set_view(self, v0, v1):
        span = max(400, min(self.dur, v1 - v0))
        v0 = min(max(0, v0), self.dur - span)
        self.v0, self.v1 = v0, v0 + span
        self.update()

    def follow(self):
        if self.pos > self.v1 or self.pos < self.v0:
            span = self.v1 - self.v0
            self.set_view(self.pos - span * 0.1, self.pos + span * 0.9)

    def x_of(self, ms):
        return self.M + (self.width() - 2 * self.M) * (ms - self.v0) / max(1, self.v1 - self.v0)

    def ms_of(self, x):
        k = (x - self.M) / max(1, self.width() - 2 * self.M)
        return int(min(max(self.v0 + k * (self.v1 - self.v0), 0), self.dur))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        x0, x1 = self.M, W - self.M
        ry, ty0, ty1 = 22, 32, H - 12
        # 눈금자
        span_s = (self.v1 - self.v0) / 1000
        px_per_s = (x1 - x0) / max(span_s, 1e-3)
        step = next((s for s in self.STEPS if s * px_per_s >= 80), self.STEPS[-1])
        f = QFont("Cascadia Mono, Consolas", 8)
        p.setFont(f)
        t = (self.v0 / 1000 // step) * step
        while t <= self.v1 / 1000 + step:
            x = self.x_of(t * 1000)
            if x0 - 1 <= x <= x1 + 1:
                p.setPen(QPen(QColor("#3a3d45"), 1))
                p.drawLine(QPointF(x, ry - 6), QPointF(x, ry))
                p.setPen(QColor(MUTED))
                lbl = fmt_t(t + self.offset)
                lbl = lbl[:-3] if step >= 1 else lbl[:-1]
                if x + 4 + p.fontMetrics().horizontalAdvance(lbl) <= x1 + self.M:
                    p.drawText(QPointF(x + 4, ry - 8), lbl)
                p.setPen(QPen(QColor("#2a2c32"), 1))
                for i in range(1, 5):
                    xm = self.x_of((t + step * i / 5) * 1000)
                    if x0 <= xm <= x1:
                        p.drawLine(QPointF(xm, ry - 3), QPointF(xm, ry))
            t += step
        # 트랙
        track = QRectF(x0, ty0, x1 - x0, ty1 - ty0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0f1013"))
        p.drawRoundedRect(track, 6, 6)
        xd = self.x_of(self.dur)
        p.setBrush(QColor("#1f2126"))
        p.drawRoundedRect(QRectF(max(x0, self.x_of(0)), ty0, max(0, min(x1, xd) - max(x0, self.x_of(0))), ty1 - ty0), 6, 6)
        xa, xb, xp = self.x_of(self.a), self.x_of(self.b), self.x_of(self.pos)
        ca, cb = max(x0, xa), min(x1, xb)
        if cb > ca:
            p.setBrush(QColor(79, 140, 255, 70))
            p.drawRect(QRectF(ca, ty0, cb - ca, ty1 - ty0))
            p.setPen(QPen(QColor(79, 140, 255, 200), 1))
            p.drawLine(QPointF(ca, ty0 + 0.5), QPointF(cb, ty0 + 0.5))
            p.drawLine(QPointF(ca, ty1 - 0.5), QPointF(cb, ty1 - 0.5))
        # In / Out 손잡이
        for x, col, side in ((xa, QColor(C_IN), 1), (xb, QColor(C_OUT), -1)):
            if not (x0 - 8 <= x <= x1 + 8):
                continue
            hot = self.drag in ("a", "b") or (self.hx is not None and abs(self.hx - x) <= 8)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            w = 4 if hot else 3
            p.drawRoundedRect(QRectF(x - w / 2, ty0 - 2, w, ty1 - ty0 + 4), 1.5, 1.5)
            p.drawPolygon(QPolygonF([QPointF(x, ty0 + 2), QPointF(x + side * 9, ty0 + 2), QPointF(x, ty0 + 11)]))
        # 마우스 위치 미리 표시
        if self.hx is not None and not self.drag and x0 <= self.hx <= x1:
            p.setPen(QPen(QColor(255, 255, 255, 60), 1))
            p.drawLine(QPointF(self.hx, ty0), QPointF(self.hx, ty1))
            tl = fmt_t(self.ms_of(self.hx) / 1000 + self.offset)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(tl) + 10
            bx = min(max(self.hx - tw / 2, x0), x1 - tw)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2a2c32"))
            p.drawRoundedRect(QRectF(bx, ty1 - 16, tw, 15), 4, 4)
            p.setPen(QColor(TEXT))
            p.drawText(QRectF(bx, ty1 - 16, tw, 15), Qt.AlignmentFlag.AlignCenter, tl)
        # 재생헤드
        if x0 - 1 <= xp <= x1 + 1:
            p.setPen(QPen(QColor("white"), 1.6))
            p.drawLine(QPointF(xp, ry + 2), QPointF(xp, ty1 + 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("white"))
            p.drawPolygon(QPolygonF([QPointF(xp - 6, ry - 6), QPointF(xp + 6, ry - 6), QPointF(xp + 6, ry), QPointF(xp, ry + 5), QPointF(xp - 6, ry)]))

    def leaveEvent(self, _):
        self.hx = None
        self.update()

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if not d:
            return
        span = self.v1 - self.v0
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            sh = -span * 0.12 * (1 if d > 0 else -1)
            self.set_view(self.v0 + sh, self.v1 + sh)
        else:
            k = 0.8 if d > 0 else 1.25
            c = self.ms_of(e.position().x())
            self.set_view(c - (c - self.v0) * k, c + (self.v1 - c) * k)

    def mousePressEvent(self, e):
        x = e.position().x()
        xa, xb = self.x_of(self.a), self.x_of(self.b)
        if abs(x - xa) <= 8 and abs(x - xa) <= abs(x - xb):
            self.drag = "a"
        elif abs(x - xb) <= 8:
            self.drag = "b"
        else:
            self.drag = "pos"
            self.seek.emit(self.ms_of(x))
        self.update()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self.hx = x
        if not self.drag:
            near = min(abs(x - self.x_of(self.a)), abs(x - self.x_of(self.b))) <= 8
            self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.PointingHandCursor)
            self.update()
            return
        ms = self.ms_of(x)
        if self.drag == "a":
            self.a = min(ms, self.b - 50)
            self.rangeChanged.emit(self.a, self.b)
            self.seek.emit(self.a)
        elif self.drag == "b":
            self.b = max(ms, self.a + 50)
            self.rangeChanged.emit(self.a, self.b)
            self.seek.emit(self.b)
        else:
            self.seek.emit(ms)
        self.update()

    def mouseReleaseEvent(self, _):
        self.drag = None
        self.update()


# ---------------- 저장된 클립 패널
class ClipPanel(QFrame):
    """현재 저장 폴더의 자른 MP4/GIF 목록 + 플레이어"""
    TW, TH = 104, 58
    thumb_ready = pyqtSignal(str, str, str, float)      # 파일 경로, 키, 썸네일 경로, 길이

    def __init__(self, owner):
        super().__init__()
        self.setObjectName("panel")
        self.owner = owner
        self.folder = ""
        self.meta = {}
        self.queue = []
        self.cur = None
        self.setMinimumWidth(260)
        V = QVBoxLayout(self)
        V.setContentsMargins(14, 12, 14, 12)
        V.setSpacing(10)
        h = QHBoxLayout()
        self.lb_head = lab("저장된 클립", "sec")
        h.addWidget(self.lb_head)
        h.addStretch(1)
        h.addWidget(tbtn("folder", lambda: self.owner.open_folder(), "폴더 열기", size=16))
        h.addWidget(tbtn("close", lambda: self.show_panel(False), "패널 닫기", size=16))
        V.addLayout(h)
        self.lb_folder = lab("", "dim")
        V.addWidget(self.lb_folder)

        self.stack = QStackedWidget()
        self.stack.setMinimumHeight(170)
        self.stack.setStyleSheet("QStackedWidget { background:#0b0c0e; border-radius:8px; }")
        self.vw = QLabel()
        self.vw.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.gif = QLabel()
        self.gif.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty = lab("목록에서 클립을 고르세요", "dim")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for w in (self.empty, self.vw, self.gif):
            self.stack.addWidget(w)
        V.addWidget(self.stack)
        c = QHBoxLayout()
        c.setSpacing(6)
        self.b_pp = tbtn("play", self.toggle, "재생/정지", size=18)
        self.sl = QSlider(Qt.Orientation.Horizontal)
        self.sl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sl.sliderMoved.connect(self.seek)
        self.sl.sliderPressed.connect(lambda: self.seek(self.sl.value()))
        self.lb_t = lab("0:00 / 0:00", "tcs")
        self.t_loop = tbtn("loop", self.loop_changed, "반복", checkable=True, size=16)
        self.t_loop.setChecked(True)
        self.t_snd = tbtn("mute", self.sound_changed, "소리", checkable=True, size=16)
        c.addWidget(self.b_pp)
        c.addWidget(self.sl, 1)
        c.addWidget(self.lb_t)
        c.addWidget(self.t_loop)
        c.addWidget(self.t_snd)
        V.addLayout(c)
        a = QHBoxLayout()
        a.setSpacing(6)
        a.addWidget(btn("편집", lambda: self.owner.load_clip(self.cur), "이 클립을 편집 소스로 불러오기 (더블클릭)", primary=True))
        a.addWidget(btn("복사", self.copy_cur, "클립보드에 파일 복사 → 팀즈·노션에 Ctrl+V", ico="copy"))
        a.addWidget(btn("", self.reveal_cur, "탐색기에서 보기", ico="folder"))
        a.addWidget(btn("", self.open_cur, "기본 플레이어로 열기", ico="external"))
        V.addLayout(a)
        V.addWidget(sep())

        self.list = QListWidget()
        self.list.setIconSize(QSize(self.TW, self.TH))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.list.currentItemChanged.connect(lambda it, _p: it and self.play(it.data(Qt.ItemDataRole.UserRole), auto=self.auto))
        self.auto = True
        self.list.itemDoubleClicked.connect(lambda it: self.owner.load_clip(it.data(Qt.ItemDataRole.UserRole)))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)
        V.addWidget(self.list, 1)

        self.mp = QMediaPlayer(self)
        self.ao = QAudioOutput(self)
        self.ao.setMuted(True)
        self.mp.setAudioOutput(self.ao)
        self.vsink = QVideoSink(self)
        self.mp.setVideoSink(self.vsink)
        self.vsink.videoFrameChanged.connect(self.vid_frame)
        self.mp.setLoops(QMediaPlayer.Loops.Infinite)
        self.mp.positionChanged.connect(self.vid_pos)
        self.mp.durationChanged.connect(lambda d: self.sl.setRange(0, d))
        self.mp.playbackStateChanged.connect(self.vid_state)
        self.movie = None
        self.thumb_busy = False
        self.thumb_ready.connect(self.thumb_done)
        self.watch = QFileSystemWatcher(self)
        self.watch.directoryChanged.connect(lambda _d: self.deb.start(600))
        self.deb = QTimer(self)
        self.deb.setSingleShot(True)
        self.deb.timeout.connect(lambda: self.refresh())
        self.hide()

    def show_panel(self, on):
        if on == self.isVisible():
            return
        self.setVisible(on)
        self.owner.st["show_clips"] = on
        save_settings(self.owner.st)
        self.owner.t_clips.blockSignals(True)
        self.owner.t_clips.setChecked(on)
        self.owner.t_clips.blockSignals(False)
        if on:
            sp = self.owner.split
            sz = sp.sizes()
            if len(sz) == 3 and sz[2] < 300:
                take = 360 - sz[2]
                sp.setSizes([max(600, sz[0] - take), sz[1], 360])
            self.refresh()
        else:
            self.stop()

    def set_folder(self, folder):
        if folder == self.folder:
            return
        if self.watch.directories():
            self.watch.removePaths(self.watch.directories())
        self.folder = folder
        if Path(folder).is_dir():
            self.watch.addPath(folder)
        if self.isVisible():
            self.refresh()

    def files(self):
        d = Path(self.folder)
        if not d.is_dir():
            return []
        fs = [f for f in d.iterdir() if f.suffix.lower() in (".mp4", ".gif") and f.is_file()]
        return sorted(fs, key=lambda f: f.stat().st_mtime, reverse=True)

    def refresh(self, select=None):
        if not self.isVisible():
            return
        if Path(self.folder).is_dir() and not self.watch.directories():
            self.watch.addPath(self.folder)
        keep = select or self.cur
        fs = self.files()
        self.lb_head.setText(f"저장된 클립  ·  {len(fs)}")
        self.lb_folder.setText(self.folder)
        self.list.blockSignals(True)
        self.list.clear()
        self.queue = []
        for f in fs:
            it = QListWidgetItem(self.item_text(f))
            it.setData(Qt.ItemDataRole.UserRole, str(f))
            it.setToolTip(str(f))
            m = self.meta.get(self.key(f))
            if m and m[0]:
                it.setIcon(QIcon(m[0]))
            else:
                it.setIcon(self.placeholder())
                self.queue.append((it, f))
            self.list.addItem(it)
        self.list.blockSignals(False)
        if not fs:
            self.stack.setCurrentWidget(self.empty)
            self.empty.setText("이 폴더에 아직 자른 클립이 없습니다")
        if keep:
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.ItemDataRole.UserRole) == keep:
                    # 저장 직후·폴더 변경 때 고른 클립은 첫 화면만 (자동 재생하면 메인 미리보기가 멈춤)
                    self.auto = False
                    self.list.setCurrentRow(i)
                    self.auto = True
                    break
        QTimer.singleShot(0, self.next_thumb)

    def placeholder(self):
        pm = QPixmap(self.TW * 2, self.TH * 2)
        pm.fill(QColor("#0b0c0e"))
        pm.setDevicePixelRatio(2)
        return QIcon(pm)

    def key(self, f):
        st = f.stat()
        return f"{f}|{st.st_mtime_ns}|{st.st_size}"

    def item_text(self, f):
        st = f.stat()
        m = self.meta.get(self.key(f))
        dur = f"  ·  {fmt_t(m[1])[:-3]}" if m and m[1] else ""
        when = time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime))
        return f"{f.name}\n{f.suffix[1:].upper()}  ·  {st.st_size / 1048576:.1f}MB{dur}  ·  {when}"

    def next_thumb(self):
        """썸네일은 백그라운드에서 하나씩 (예전엔 화면 스레드에서 ffmpeg를 돌려 메인 미리보기가 0.3~0.6초씩 멈췄음)"""
        if self.thumb_busy or not self.queue:
            return
        _it, f = self.queue.pop(0)
        try:
            k = self.key(f)
        except OSError:
            return QTimer.singleShot(0, self.next_thumb)
        self.thumb_busy = True
        ff = self.owner.ff
        threading.Thread(target=self.make_thumb, args=(ff, str(f), k), daemon=True).start()

    def make_thumb(self, ff, f, k):
        tp, dur = "", 0.0
        try:
            tdir = CACHE / "thumbs"
            tdir.mkdir(parents=True, exist_ok=True)
            tpp = tdir / (hashlib.md5(k.encode("utf-8")).hexdigest() + ".jpg")
            if ff:
                r = subprocess.run([ff, "-hide_banner", "-y", "-ss", "0.3", "-i", f, "-frames:v", "1",
                                    "-vf", f"scale={self.TW * 2}:{self.TH * 2}:force_original_aspect_ratio=decrease,"
                                           f"pad={self.TW * 2}:{self.TH * 2}:(ow-iw)/2:(oh-ih)/2:color=0x0b0c0e", str(tpp)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NOWIN)
                m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
                if m:
                    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            tp = str(tpp) if tpp.exists() else ""
        except (OSError, RuntimeError, ValueError):
            pass
        try:
            self.thumb_ready.emit(f, k, tp, dur)
        except RuntimeError:          # 창이 닫힌 뒤
            pass

    def thumb_done(self, f, k, tp, dur):
        self.thumb_busy = False
        self.meta[k] = (tp, dur)
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == f:
                if tp:
                    it.setIcon(QIcon(tp))
                try:
                    it.setText(self.item_text(Path(f)))
                except OSError:
                    pass
                break
        QTimer.singleShot(0, self.next_thumb)

    def vid_state(self, st):
        playing = st == QMediaPlayer.PlaybackState.PlayingState
        self.b_pp.setIcon(icon("pause" if playing else "play", TEXT, 18))
        if playing:                               # 클립을 보면 메인 미리보기는 잠시 멈춤 (한 번에 하나만 재생)
            mp = getattr(self.owner, "player", None)
            if mp and mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                mp.pause()

    def pause_video(self):
        if self.mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.mp.pause()

    def stop(self):
        self.mp.stop()
        if self.movie:
            self.movie.stop()

    def play(self, path, auto=True):
        self.stop()
        self.cur = path
        if not path or not Path(path).exists():
            self.stack.setCurrentWidget(self.empty)
            return
        if path.lower().endswith(".gif"):
            self.mp.setSource(QUrl())
            self.movie = QMovie(path)
            self.movie.setCacheMode(QMovie.CacheMode.CacheAll)
            self.movie.jumpToFrame(0)
            sz = self.movie.currentImage().size()
            if sz.width() > 0:
                sz.scale(self.stack.size(), Qt.AspectRatioMode.KeepAspectRatio)
                self.movie.setScaledSize(sz)
            self.movie.frameChanged.connect(self.gif_frame)
            self.gif.setMovie(self.movie)
            self.stack.setCurrentWidget(self.gif)
            self.sl.setRange(0, max(0, self.movie.frameCount() - 1))
            self.movie.start()
            if not auto:
                self.movie.setPaused(True)
            self.b_pp.setIcon(icon("pause" if auto else "play", TEXT, 18))
        else:
            self.movie = None
            self.gif.clear()
            self.vw.clear()
            self.stack.setCurrentWidget(self.vw)
            self.mp.setSource(QUrl.fromLocalFile(path))
            self.mp.play() if auto else self.mp.pause()      # pause = 첫 화면만 보여 줌

    def toggle(self):
        if self.stack.currentWidget() is self.gif and self.movie:
            run = self.movie.state() == QMovie.MovieState.Running
            if self.movie.state() == QMovie.MovieState.NotRunning:
                self.movie.start()
            else:
                self.movie.setPaused(run)
            self.b_pp.setIcon(icon("play" if run else "pause", TEXT, 18))
        elif self.stack.currentWidget() is self.vw:
            if self.mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self.mp.pause()
            else:
                self.mp.play()

    def seek(self, v):
        if self.stack.currentWidget() is self.gif and self.movie:
            self.movie.jumpToFrame(v)
        else:
            self.mp.setPosition(v)

    def vid_frame(self, f):
        if not self.isVisible():
            return
        img = f.toImage()
        if not img.isNull():
            dpr = self.devicePixelRatioF()
            sz = img.size().scaled(self.stack.size() * dpr, Qt.AspectRatioMode.KeepAspectRatio)
            pm = QPixmap.fromImage(img.scaled(sz, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.FastTransformation if
                                              self.mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                                              else Qt.TransformationMode.SmoothTransformation))
            pm.setDevicePixelRatio(dpr)
            self.vw.setPixmap(pm)

    def vid_pos(self, p):
        if not self.sl.isSliderDown():
            self.sl.setValue(p)
        self.lb_t.setText(f"{fmt_t(p / 1000)[:-3]} / {fmt_t(self.mp.duration() / 1000)[:-3]}")

    def gif_frame(self, n):
        if not self.sl.isSliderDown():
            self.sl.setValue(n)
        fc = max(1, self.movie.frameCount())
        self.lb_t.setText(f"{n + 1}/{fc}f")
        if n >= fc - 1 and not self.t_loop.isChecked():
            self.movie.setPaused(True)
            self.b_pp.setIcon(icon("play", TEXT, 18))

    def loop_changed(self, on):
        if hasattr(self, "mp"):
            self.mp.setLoops(QMediaPlayer.Loops.Infinite if on else 1)

    def sound_changed(self, on):
        if hasattr(self, "ao"):
            self.ao.setMuted(not on)
        self.t_snd.setIcon(icon("sound" if on else "mute", TEXT, 16))

    def open_path(self, p):
        if p:
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    def open_cur(self):
        self.open_path(self.cur)

    def copy_cur(self, p=None):
        p = p if isinstance(p, str) else self.cur
        if p:
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(p)])
            QApplication.clipboard().setMimeData(md)
            self.owner.set_status(f"클립보드에 복사됨 — {Path(p).name}", "ok")

    def reveal_cur(self, p=None):
        p = p if isinstance(p, str) else self.cur
        if not p:
            return
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(Path(p))])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(p).parent)))

    def menu(self, pos):
        it = self.list.itemAt(pos)
        if not it:
            return
        p = it.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        m.addAction(icon("crop", TEXT, 16), "편집 소스로 불러오기", lambda: self.owner.load_clip(p))
        m.addSeparator()
        m.addAction(icon("copy", TEXT, 16), "클립보드에 복사", lambda: self.copy_cur(p))
        m.addAction(icon("folder", TEXT, 16), "탐색기에서 보기", lambda: self.reveal_cur(p))
        m.addAction(icon("external", TEXT, 16), "기본 플레이어로 열기", lambda: self.open_path(p))
        m.exec(self.list.mapToGlobal(pos))


SHORTCUTS = [("Space / K", "재생 · 정지"), ("← / →", "5초 뒤로 · 앞으로 (유튜브처럼)"), ("Shift + ← / → · J / L", "1초"),
             (", / .", "1프레임 (정지)"), ("T", "시간 입력칸 (왼쪽 아래) → 그 지점 + 주변 구간"),
             ("I / O", "현재 위치를 시작 · 끝으로"), ("Shift + I / O", "시작 · 끝으로 이동"), ("R", "구간 반복 켜기/끄기"),
             ("F", "타임라인을 구간에 맞춤"), ("Shift + F", "타임라인 전체 보기"), ("휠 / Shift+휠", "타임라인 확대 · 이동"),
             ("Ctrl + V", "유튜브 주소 붙여넣기"), ("Ctrl + L", "주소 칸으로"), ("Ctrl + E / G", "MP4 · GIF 내보내기"),
             ("화면 드래그", "크롭 (빈 곳 = 새로, 더블클릭 = 전체)")]


class VideoEditor(QMainWindow):
    def __init__(self, preset=None):
        super().__init__()
        self.setWindowTitle("Video Cutter")
        self.setAcceptDrops(True)
        self.st = load_settings()
        self.ff, self.ffdir = ffmpeg_paths()
        self.src = None
        self.info = {}
        self.offset = 0.0
        self.src_url = ""
        self.pending = None
        self.mode = "file"
        self.got_frame = False
        self.fell_back = False
        self.seek_on_load = None
        self.proc = None
        self.pf, self.pf_url, self.pf_t0, self.pf_wait = None, "", 0.0, False   # 주소 붙여넣을 때 미리 정보 확인
        self.pf_timer = QTimer(self)
        self.pf_timer.setSingleShot(True)
        self.pf_timer.timeout.connect(self.start_prefetch)
        self.ysrv = YtdlpServer(self)                 # yt-dlp를 미리 띄워 둠 (정보 확인 시간 단축)
        self.probe = None
        self.thumb = None                             # (영상 id, QImage) 스트림이 열리기 전에 먼저 보여 줄 썸네일
        # 유튜브 주소를 복사하는 순간(붙여넣기 전) 정보 확인 시작 → [열기]까지 걸리는 시간 단축. 유튜브 주소일 때만 반응
        QApplication.clipboard().dataChanged.connect(self.clipboard_changed)
        self.busy_t0, self.busy_label, self.busy_pct = 0, "", None
        self.upd = None
        self.cleaned = clean_cache()
        self.setStyleSheet(QSS.replace("%CHECK%", check_png()))

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        R = QVBoxLayout(root)
        R.setContentsMargins(10, 10, 10, 6)
        R.setSpacing(8)

        # ---- 상단 바
        top = panel()
        T = QHBoxLayout(top)
        T.setContentsMargins(12, 8, 8, 8)
        T.setSpacing(8)
        brand = lab("✂  Video Cutter", "brand")
        T.addWidget(brand)
        T.addSpacing(8)
        self.ed_url = QLineEdit()
        self.ed_url.setObjectName("url")
        self.ed_url.setPlaceholderText("유튜브 주소를 붙여넣고 Enter  —  t= 가 있으면 그 지점부터 재생")
        self.ed_url.addAction(icon("link", MUTED, 16), QLineEdit.ActionPosition.LeadingPosition)
        self.ed_url.setClearButtonEnabled(True)
        self.ed_url.returnPressed.connect(self.load_url)
        T.addWidget(self.ed_url, 1)
        self.b_get = btn("열기", self.load_url, "스트리밍으로 열기 (Enter)", primary=True)
        T.addWidget(self.b_get)
        T.addSpacing(6)
        T.addWidget(lab("시작", "mut"))
        self.ed_start = QLineEdit("0")
        self.ed_start.setObjectName("tcEdit")
        self.ed_start.setFixedWidth(78)
        self.ed_start.setToolTip("불러올 시작 지점 (83 또는 1:23). 주소의 t= 값이 자동으로 들어갑니다.")
        self.ed_start.returnPressed.connect(self.load_url)
        T.addWidget(self.ed_start)
        T.addWidget(lab("길이", "mut"))
        self.sp_len = QSpinBox()
        self.sp_len.setRange(0, 7200)
        self.sp_len.setSingleStep(10)
        self.sp_len.setSuffix(" 초")
        self.sp_len.setSpecialValueText("전체")
        self.sp_len.setFixedWidth(78)
        self.sp_len.setValue(int(self.st.get("load_len", 0)))
        self.sp_len.setToolTip("열 때 [시작]부터 이 길이만큼을 IN/OUT 구간으로 잡습니다. 전체 = 처음 8초.\n"
                               "스트리밍이 막혀 미리보기본을 받아야 할 때는 이 구간만 받습니다.")
        self.sp_len.valueChanged.connect(lambda v: (self.st.update(load_len=v), save_settings(self.st)))
        T.addWidget(self.sp_len)
        self.ed_url.textChanged.connect(self.url_changed)
        T.addSpacing(6)
        T.addWidget(btn("파일", self.open_file, "로컬 영상 열기", ico="folder"))
        T.addSpacing(10)
        T.addWidget(lab("저장 화질", "mut"))
        self.cb_h = QComboBox()
        self.cb_h.addItems(["1080", "720", "480"])
        self.cb_h.setCurrentText(str(self.st["height"]))
        self.cb_h.setToolTip("내보낼 때 받을 최대 화질(p). 미리보기 화질과는 별개")
        self.cb_h.currentTextChanged.connect(lambda _t: hasattr(self, "lb_q") and self.update_quality())
        T.addWidget(self.cb_h)
        T.addSpacing(4)
        T.addWidget(tbtn("help", self.show_help, "단축키"))
        self.t_clips = tbtn("clips", lambda on: self.clips.show_panel(on), "저장된 클립 패널", checkable=True)
        T.addWidget(self.t_clips)
        R.addWidget(top)

        # ---- 본문: 가운데(뷰어·트랜스포트·타임라인) | 인스펙터 | 저장된 클립
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(8)
        self.split.setChildrenCollapsible(False)
        R.addWidget(self.split, 1)

        center = QWidget()
        C = QVBoxLayout(center)
        C.setContentsMargins(0, 0, 0, 0)
        C.setSpacing(8)
        vp = panel()
        VP = QVBoxLayout(vp)
        VP.setContentsMargins(12, 10, 12, 8)
        VP.setSpacing(0)
        vh = QHBoxLayout()
        self.lb_badge = lab("", "badge")
        self.lb_badge.hide()
        self.lb_title = lab("소스 없음", "mut")
        vh.addWidget(self.lb_badge)
        vh.addWidget(self.lb_title, 1)
        self.lb_q = lab("", "qok")
        self.lb_q.hide()
        vh.addWidget(self.lb_q)
        vh.addSpacing(8)
        self.lb_meta = lab("", "dim")
        vh.addWidget(self.lb_meta)
        VP.addLayout(vh)
        VP.addSpacing(8)
        self.view = VideoView()
        self.view.overlay.changed.connect(self.crop_changed)
        VP.addWidget(self.view, 1)
        C.addWidget(vp, 1)

        # 타임라인 + 트랜스포트: 영상 바로 아래에 붙인 한 줄 컨트롤
        self.tl = Timeline()
        self.tl.setToolTip("휠 = 확대 · Shift+휠 = 이동 · 손잡이 드래그 = 시작/끝")
        self.tl.seek.connect(self.seek_to)
        self.tl.rangeChanged.connect(self.range_changed)
        VP.addSpacing(2)
        VP.addWidget(self.tl)
        TP = QHBoxLayout()
        TP.setContentsMargins(0, 4, 0, 0)
        TP.setSpacing(2)
        self.lb_now = TimeEdit(self.go_time)
        self.lb_now.setMinimumWidth(100)
        TP.addWidget(self.lb_now)
        TP.addSpacing(4)
        self.lb_dur = lab("/ 0:00.00", "tcs")
        self.lb_dur.setMinimumWidth(78)
        TP.addWidget(self.lb_dur)
        TP.addStretch(1)
        self.b_toin = tbtn("to_in", lambda: self.seek_to(self.tl.a), "시작으로 (Shift+I)")
        TP.addWidget(self.b_toin)
        for ico_, ms, tip in (("back", -5000, "5초 뒤로 (← · 1초: J · Shift+←)"), ("frame_prev", -1, "1프레임 뒤로 ( , )")):
            b = tbtn(ico_, lambda _=False, m=ms: self.step(m), tip)
            b.setAutoRepeat(True)
            TP.addWidget(b)
        TP.addSpacing(4)
        self.b_play = tbtn("play", self.toggle_play, "재생 · 정지 (Space)", size=18, color="white")
        self.b_play.setObjectName("play")
        self.b_play.setFixedSize(34, 34)
        TP.addWidget(self.b_play)
        TP.addSpacing(4)
        for ico_, ms, tip in (("frame_next", 1, "1프레임 앞으로 ( . )"), ("fwd", 5000, "5초 앞으로 (→ · 1초: L · Shift+→)")):
            b = tbtn(ico_, lambda _=False, m=ms: self.step(m), tip)
            b.setAutoRepeat(True)
            TP.addWidget(b)
        self.b_toout = tbtn("to_out", lambda: self.seek_to(self.tl.b), "끝으로 (Shift+O)")
        TP.addWidget(self.b_toout)
        TP.addStretch(1)
        self.chk_loop = tbtn("loop", None, "구간 반복 (R)", checkable=True)
        self.chk_loop.setChecked(bool(self.st["loop"]))
        TP.addWidget(self.chk_loop)
        self.chk_snd = tbtn("sound" if self.st["preview_sound"] else "mute", self.sound_toggled, "미리보기 소리", checkable=True)
        self.chk_snd.setChecked(bool(self.st["preview_sound"]))
        TP.addWidget(self.chk_snd)
        TP.addSpacing(6)
        self.b_fitr = btn("구간 맞춤", lambda: self.tl.fit_range(), "타임라인을 구간에 맞춤 (F)")
        self.b_fita = btn("전체", lambda: self.tl.fit_all(), "타임라인 전체 보기 (Shift+F)")
        TP.addWidget(self.b_fitr)
        TP.addWidget(self.b_fita)
        VP.addLayout(TP)
        self._rw = ResizeWatch(center, self.compact_transport)   # 좁으면 덜 중요한 버튼을 숨겨 겹침 방지
        self.split.addWidget(center)

        # ---- 인스펙터
        ins = panel()
        ins.setMinimumWidth(290)
        ins.setMaximumWidth(380)
        O = QVBoxLayout(ins)
        O.setContentsMargins(0, 0, 0, 0)
        O.setSpacing(0)
        body = QWidget()
        body.setObjectName("insBody")
        I = QVBoxLayout(body)
        I.setContentsMargins(16, 14, 16, 8)
        I.setSpacing(10)
        sc = QScrollArea()            # 창이 낮으면 인스펙터만 스크롤 (내보내기 버튼은 아래 고정)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setStyleSheet("QScrollArea, #insBody { background: transparent; }")
        sc.setWidget(body)
        O.addWidget(sc, 1)
        # 세로 스크롤바가 생기면 그만큼 오른쪽 여백을 줄여 내용 오른쪽 끝을 아래 내보내기 버튼과 맞춤
        sb_ = sc.verticalScrollBar()
        O.setContentsMargins(0, 0, 4, 0)               # 스크롤바가 카드 테두리를 가리지 않게 카드 안쪽 4px 여백
        I.setContentsMargins(16, 14, 12, 8)            # 12 + 4 = 16 (아래 내보내기 버튼과 같은 끝선)
        sb_.rangeChanged.connect(lambda _a, mx: I.setContentsMargins(16, 14, 4 if mx > 0 else 12, 8))

        I.addWidget(lab("구간", "sec"))
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.ed_a, self.ed_b = QLineEdit(), QLineEdit()
        for ed in (self.ed_a, self.ed_b):
            ed.setObjectName("tcEdit")
            ed.editingFinished.connect(self.times_typed)
        g.addWidget(lab("IN", "tagIn"), 0, 0)
        g.addWidget(self.ed_a, 0, 1)
        g.addWidget(tbtn("mark_in", self.mark_a, "현재 위치를 시작으로 (I)", size=18), 0, 2)
        g.addWidget(lab("OUT", "tagOut"), 1, 0)
        g.addWidget(self.ed_b, 1, 1)
        g.addWidget(tbtn("mark_out", self.mark_b, "현재 위치를 끝으로 (O)", size=18), 1, 2)
        I.addLayout(g)
        lr = QHBoxLayout()
        lr.addWidget(lab("길이", "mut"))
        lr.addStretch(1)
        self.lb_len = lab("0.00s", "big")
        lr.addWidget(self.lb_len)
        I.addLayout(lr)
        I.addWidget(sep())

        cr = QHBoxLayout()
        cr.addWidget(lab("크롭", "sec"))
        cr.addStretch(1)
        b = btn("전체 화면", self.crop_full, "크롭 해제 (화면 더블클릭과 같음)", ico="crop")
        cr.addWidget(b)
        I.addLayout(cr)
        self.lb_crop = lab("—", "mut")
        I.addWidget(self.lb_crop)
        I.addWidget(lab("화면을 드래그해 영역 지정 · 더블클릭 = 전체", "dim"))
        I.addWidget(sep())

        I.addWidget(lab("저장", "sec"))
        self.folder = folder_for(self.st, self.st["last_boss"])
        self.lb_folder = lab("", "mut")
        self.lb_folder.setWordWrap(True)
        I.addWidget(self.lb_folder)
        fr = QHBoxLayout()
        fr.setSpacing(6)
        fr.addWidget(btn("폴더 선택", self.pick_folder, "저장 폴더 바꾸기 (이 보스의 폴더로 기억)", ico="folder"), 1)
        fr.addWidget(btn("폴더 열기", self.open_folder, "탐색기에서 저장 폴더 열기", ico="external"), 1)
        I.addLayout(fr)
        I.addSpacing(4)
        g2 = QGridLayout()
        g2.setHorizontalSpacing(8)
        g2.setVerticalSpacing(6)
        self.cb_boss = QComboBox()
        self.cb_boss.setEditable(True)
        self.cb_boss.addItems(self.st["bosses"])
        self.cb_boss.setCurrentText(self.st["last_boss"])
        self.cb_boss.lineEdit().setPlaceholderText("보스 / 몹 이름")
        self.cb_boss.currentTextChanged.connect(self.boss_changed)
        self.cb_boss.lineEdit().editingFinished.connect(self.boss_confirmed)
        self.cb_boss.activated.connect(lambda _i: self.boss_confirmed())
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("패턴 메모  (예: 지연내려찍기)")
        self.ed_name.textChanged.connect(self.update_outname)
        g2.addWidget(lab("보스", "mut"), 0, 0)
        g2.addWidget(self.cb_boss, 0, 1)
        g2.addWidget(lab("메모", "mut"), 1, 0)
        g2.addWidget(self.ed_name, 1, 1)
        I.addLayout(g2)
        self.lb_next = lab("", "mut")
        I.addWidget(self.lb_next)
        I.addWidget(sep())

        I.addWidget(lab("옵션", "sec"))
        self.chk_mute = QCheckBox("MP4 소리 빼기")
        self.chk_mute.setChecked(bool(self.st["mute"]))
        I.addWidget(self.chk_mute)
        sr = QHBoxLayout()
        sr.setSpacing(8)
        self.chk_speed = QCheckBox("속도 배율")
        self.chk_speed.setToolTip("MP4·GIF를 느리게/빠르게 내보내기 (구간 길이 ÷ 배율 = 결과 길이). 소리도 같이 늘어남")
        self.chk_speed.setChecked(bool(self.st["speed_on"]))
        self.cb_speed = QComboBox()
        self.cb_speed.setEditable(True)
        self.cb_speed.addItems(["x0.1", "x0.25", "x0.5", "x0.75", "x1.25", "x1.5", "x2"])
        self.cb_speed.setCurrentText(f"x{float(self.st['speed']):g}")
        self.cb_speed.setToolTip("목록에 없으면 직접 입력 (0.1~4, 예: x0.3)")
        sr.addWidget(self.chk_speed)
        sr.addWidget(self.cb_speed, 1)
        I.addLayout(sr)
        self.chk_slabel = QCheckBox("배율표시")
        self.chk_slabel.setToolTip("영상 좌상단에 'x0.5 Speed'처럼 크고 흰 글씨로 표시 (미리보기 화면에 보이는 그대로)")
        self.chk_slabel.setChecked(bool(self.st["speed_label"]))
        I.addWidget(self.chk_slabel)
        self.chk_speed.toggled.connect(self.speed_ui)
        self.chk_slabel.toggled.connect(self.speed_ui)
        self.cb_speed.currentTextChanged.connect(self.speed_ui)
        self.cb_speed.lineEdit().editingFinished.connect(self.speed_fix)
        gr = QHBoxLayout()
        gr.addWidget(lab("GIF", "mut"))
        self.sp_fps = QSpinBox()
        self.sp_fps.setRange(5, 30)
        self.sp_fps.setSuffix(" fps")
        self.sp_fps.setValue(int(self.st["gif_fps"]))
        self.cb_gw = QComboBox()
        self.cb_gw.addItems(["480", "640", "720", "960", "원본"])
        self.cb_gw.setCurrentText(str(self.st["gif_w"]) if self.st["gif_w"] else "원본")
        self.cb_gw.setToolTip("GIF 최대 폭(px)")
        gr.addWidget(self.sp_fps, 1)
        gr.addWidget(self.cb_gw, 1)
        I.addLayout(gr)
        self.chk_copy = QCheckBox("내보낸 파일을 클립보드에 복사")
        self.chk_copy.setToolTip("팀즈 · 노션 · 탐색기에 Ctrl+V로 바로 붙이기")
        self.chk_copy.setChecked(bool(self.st["copy_clip"]))
        I.addWidget(self.chk_copy)
        for w in (self.chk_mute, self.chk_copy, self.chk_speed, self.chk_slabel):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            w.setCursor(Qt.CursorShape.PointingHandCursor)
        I.addWidget(sep())
        cr2 = QHBoxLayout()
        cr2.setSpacing(4)
        cr2.addWidget(lab("캐시", "sec"))
        self.lb_cache = lab("", "mut")
        cr2.addWidget(self.lb_cache, 1)
        cr2.addWidget(btn("비우기", self.clear_cache, "캐시 폴더의 미리보기·받은 구간·썸네일을 모두 지움"))
        cr2.addWidget(tbtn("folder", self.pick_cache, "캐시 폴더 변경", size=16))
        cr2.addWidget(tbtn("external", lambda: (CACHE.mkdir(parents=True, exist_ok=True),
                                                QDesktopServices.openUrl(QUrl.fromLocalFile(str(CACHE)))), "캐시 폴더 열기", size=16))
        I.addLayout(cr2)
        self.lb_auto = lab("", "dim")
        self.lb_auto.setWordWrap(True)
        I.addWidget(self.lb_auto)
        self.lb_ytdlp = lab("", "dim")
        I.addWidget(self.lb_ytdlp)
        I.addStretch(1)
        self.b_mp4 = btn("MP4 내보내기", lambda: self.export("mp4"), "Ctrl+E", primary=True, big=True)
        self.b_gif = btn("GIF 내보내기", lambda: self.export("gif"), "Ctrl+G", big=True)
        F = QVBoxLayout()
        F.setContentsMargins(16, 8, 12, 14)
        F.setSpacing(8)
        F.addWidget(self.b_mp4)
        F.addWidget(self.b_gif)
        O.addLayout(F)
        # 인스펙터 내용이 잘리지 않을 만큼은 항상 확보 (글꼴이 넓은 환경 대비 여유 포함)
        ins.setMinimumWidth(max(300, body.minimumSizeHint().width() + 18))
        self.split.addWidget(ins)

        self.clips = ClipPanel(self)
        self.split.addWidget(self.clips)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setStretchFactor(2, 0)

        # ---- 상태 표시줄
        sb = QStatusBar()
        sb.setSizeGripEnabled(False)
        self.setStatusBar(sb)
        self.status = QLabel("준비됨")
        self.status.setContentsMargins(8, 0, 0, 0)
        sb.addWidget(self.status, 1)
        self.prog = LoadBar()
        self.prog.hide()
        sb.addPermanentWidget(self.prog)
        self.b_cancel = btn("취소", self.cancel)
        self.b_cancel.setStyleSheet("padding: 2px 10px;")
        self.b_cancel.hide()
        sb.addPermanentWidget(self.b_cancel)
        self.status_t = QTimer(self)
        self.status_t.setSingleShot(True)
        self.status_t.timeout.connect(lambda: self.status.setStyleSheet(f"color:{MUTED};"))

        QShortcut(QKeySequence("Ctrl+E"), self, lambda: self.export("mp4"))
        QShortcut(QKeySequence("Ctrl+G"), self, lambda: self.export("gif"))
        QShortcut(QKeySequence("Ctrl+L"), self, lambda: (self.ed_url.setFocus(), self.ed_url.selectAll()))
        QShortcut(QKeySequence("Ctrl+O"), self, self.open_file)
        self.busy_timer = QTimer(self)
        self.busy_timer.timeout.connect(self.busy_tick)

        if HAS_MM:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(0.6)
            self.audio.setMuted(not self.chk_snd.isChecked())
            self.player.setAudioOutput(self.audio)
            self.sink = QVideoSink(self)
            self.player.setVideoSink(self.sink)
            self.sink.videoFrameChanged.connect(self.on_frame)
            self.player.positionChanged.connect(self.on_pos)
            self.player.durationChanged.connect(self.on_dur)
            self.player.playbackStateChanged.connect(self.on_state)
            self.player.mediaStatusChanged.connect(self.on_media)
            self.player.errorOccurred.connect(self.on_error)
        else:
            self.player = None
            self.set_status("PyQt6 QtMultimedia가 없어 재생이 안 됩니다: py -3 -m pip install -U PyQt6", "err")
        if not self.ff:
            self.set_status("ffmpeg 없음: py -3 -m pip install imageio-ffmpeg", "err")
        self.update_outname()
        self.set_enabled_edit(False)
        self.fit_to_screen()
        self.split.setSizes([1200, 330, 0])
        for sig in (self.chk_mute.toggled, self.chk_copy.toggled, self.chk_loop.toggled, self.sp_fps.valueChanged,
                    self.cb_gw.currentTextChanged, self.cb_h.currentTextChanged):
            sig.connect(self.save_opts)
        self.speed_ui()
        if self.st["show_clips"] and self.width() >= 1400:   # 좁은 화면에선 처음엔 접어 둠 (설정은 그대로)
            QTimer.singleShot(0, lambda: self.clips.show_panel(True))
        self.update_cache_label()
        self.update_ytdlp_label()
        if FROZEN and not self.st.get("cache_dir"):
            QTimer.singleShot(400, self.first_run_cache)
        QTimer.singleShot(2500, self.auto_update_ytdlp)
        if FROZEN or importlib.util.find_spec("yt_dlp") is not None:
            QTimer.singleShot(800, self.ysrv.start)      # 창이 뜬 뒤 yt-dlp를 미리 띄워 둠
        if preset:
            QTimer.singleShot(200, lambda: self.apply_preset(preset))

    def save_opts(self, *_):
        """옵션은 바꾸는 즉시 기억"""
        gw = self.cb_gw.currentText()
        self.st.update(mute=self.chk_mute.isChecked(), copy_clip=self.chk_copy.isChecked(),
                       loop=self.chk_loop.isChecked(), gif_fps=self.sp_fps.value(),
                       gif_w=int(gw) if gw.isdigit() else 0, height=self.cb_h.currentText(),
                       speed_on=self.chk_speed.isChecked(), speed_label=self.chk_slabel.isChecked())
        k = parse_speed(self.cb_speed.currentText())
        if k:
            self.st["speed"] = k
        save_settings(self.st)

    def speed(self):
        """내보낼 배율 (꺼져 있거나 잘못 입력이면 1)"""
        return (parse_speed(self.cb_speed.currentText()) or 1.0) if self.chk_speed.isChecked() else 1.0

    def speed_ui(self, *_):
        """배율 옵션을 켰을 때만 배율 칸·배율표시 토글이 보임. 배율표시는 화면에 미리 그려 줌"""
        on = self.chk_speed.isChecked()
        self.cb_speed.setVisible(on)
        self.chk_slabel.setVisible(on)
        k = parse_speed(self.cb_speed.currentText())
        self.chk_slabel.setText(f"배율표시  ({speed_text(k)})" if k else "배율표시")
        self.view.overlay.label = speed_text(k) if (on and k and k != 1 and self.chk_slabel.isChecked()) else ""
        self.view.overlay.update()
        if hasattr(self, "status"):
            self.save_opts()

    def speed_fix(self):
        """직접 입력한 배율을 x0.3 형태로 정리 (잘못되면 마지막 값으로)"""
        k = parse_speed(self.cb_speed.currentText())
        self.cb_speed.setCurrentText(f"x{(k or float(self.st['speed'])):g}")
        if not k:
            self.set_status("배율은 0.1 ~ 4 사이로 입력하세요 (예: x0.5)", "warn")

    def compact_transport(self, w):
        if not getattr(self, "_tc_w", 0):          # 시간 표시 글꼴(QSS)이 적용된 뒤 실제 글자 폭만큼 자리 확보
            self.lb_now.ensurePolished()
            self._tc_w = self.lb_now.fontMetrics().horizontalAdvance("00:00.00") + 22   # 테두리·여백 포함
            self.lb_now.setMinimumWidth(max(100, self._tc_w))
            self.lb_now.setMaximumWidth(max(100, self._tc_w) + 30)
        for b in (self.b_fitr, self.b_fita):
            b.setVisible(w >= 640)
        self.lb_dur.setVisible(w >= 470)
        for b in (self.b_toin, self.b_toout):      # 단축키(Shift+I/O)는 그대로 동작
            b.setVisible(w >= 450)

    def fit_to_screen(self):
        """처음 열 때 화면(작업 표시줄 제외)에 다 들어오게 크기·위치 조정 → 카드가 잘리지 않게"""
        scr = QApplication.primaryScreen()
        av = scr.availableGeometry() if scr else QRect(0, 0, 1560, 940)
        fw = self.frameGeometry().height() - self.geometry().height()   # 제목 표시줄 높이 (보통 30 안팎)
        tb = max(fw, 32)
        w = min(1600, av.width() - 16)
        h = min(1000, av.height() - tb - 16)     # 인스펙터 카드가 스크롤 없이 다 보이는 높이
        self.setMinimumSize(min(1100, av.width() - 16), min(700, av.height() - tb - 16))
        self.resize(w, h)
        self.move(av.x() + (av.width() - w) // 2, av.y() + max(0, (av.height() - h - tb) // 2))
        if av.width() < 1280 or av.height() < 760:
            QTimer.singleShot(0, self.showMaximized)

    # ---------------- 상태 표시
    def set_status(self, s, kind="info"):
        col = {"ok": C_OK, "err": C_ERR, "warn": C_WARN}.get(kind, TEXT)
        self.status.setText(s)
        self.status.setStyleSheet(f"color:{col};")
        if kind != "busy":
            self.status_t.start(6000)

    def set_enabled_edit(self, on):
        for b in (self.b_mp4, self.b_gif):
            b.setEnabled(on and self.proc is None)

    def busy(self, label, lo=0.0, hi=1.0, est=8.0, keep=False):
        """lo~hi: 이 작업이 전체 진행 바에서 차지하는 구간, est: 실제 %가 없을 때 예상 시간(초)"""
        self.busy_label, self.busy_t0, self.busy_pct = label, time.time(), None
        self.busy_rng = (lo, hi, est)
        self.busy_timer.start(150)
        self.b_get.setEnabled(False)
        self.set_enabled_edit(False)
        if not (keep and self.prog.isVisible()):
            self.prog.start()
        self.b_cancel.setEnabled(True)
        self.b_cancel.show()
        self.busy_tick()

    def idle(self, keep_bar=False):
        self.busy_timer.stop()
        self.b_get.setEnabled(True)
        if not keep_bar:
            self.prog.finish() if self.prog.isVisible() else None
        # [취소]를 바와 같이 숨김 → 먼저 사라지면 꽉 찬 바가 옆으로 밀려 보임
        self.b_cancel.setEnabled(False)
        QTimer.singleShot(700, self.hide_cancel)
        self.set_enabled_edit(bool(self.src))
        if hasattr(self, "lb_cache"):
            self.update_cache_label()

    def hide_cancel(self):
        if self.proc is None and not self.busy_timer.isActive() and not self.prog.isVisible():
            self.b_cancel.hide()
        elif self.proc is None and not self.busy_timer.isActive():
            QTimer.singleShot(200, self.hide_cancel)

    def busy_tick(self):
        lo, hi, est = getattr(self, "busy_rng", (0.0, 1.0, 8.0))
        el = time.time() - self.busy_t0
        k = self.busy_pct / 100 if self.busy_pct is not None else 0.9 * (1 - math.exp(-el / max(est, 0.5)))
        self.prog.set_target(lo + (hi - lo) * k)
        self.status.setText(f"{self.busy_label}  ·  {time.time() - self.busy_t0:.0f}초")
        self.status.setStyleSheet(f"color:{TEXT};")

    def cancel(self):
        if self.proc:
            p = self.proc
            self.proc = None
            if p is self.pf:
                self.pf, self.pf_wait = None, False
            p.finished.disconnect()
            p.kill()
            self.idle()
            self.set_status("취소했습니다", "warn")

    def show_help(self):
        m = QMenu(self)
        m.setStyleSheet(m.styleSheet() + " QMenu::item:disabled { color: #e7e8eb; }")
        for k, v in SHORTCUTS:
            a = m.addAction(f"{k:<16}  {v}")
            a.setEnabled(False)
        m.exec(self.mapToGlobal(QPoint(self.width() - 420, 60)))

    # ---------------- 불러오기
    def apply_preset(self, p):
        if p.get("speed"):
            self.cb_speed.setCurrentText(f"x{p['speed']:g}")
            self.chk_speed.setChecked(p["speed"] != 1)
            self.chk_slabel.setChecked(bool(p.get("speed_label")))
        if p.get("boss"):
            self.cb_boss.setCurrentText(p["boss"])
        if p.get("name"):
            self.ed_name.setText(p["name"])
        if p.get("s") is not None:
            self.pending = (p.get("s"), p.get("e"))
        if p.get("file"):
            return self.load_file(p["file"])
        self.ed_url.setText(p["url"])
        self.load_url()

    def load_url(self):
        url = self.ed_url.text().strip()
        if not url:
            return
        if not is_url(url) and Path(url.strip('"')).exists():
            return self.load_file(url.strip('"'))
        if self.proc:
            return
        if not self.ff:
            return self.set_status("ffmpeg 없음: py -3 -m pip install imageio-ffmpeg", "err")
        if not has_ytdlp():
            return self.install_ytdlp()
        start = parse_t(self.ed_start.text().strip() or "0")
        if start is None or start < 0:
            self.ed_start.setFocus()
            return self.set_status("시작 시간 형식: 83 또는 1:23", "warn")
        self.load_req = (url, start, self.sp_len.value())
        lj = getattr(self, "last_j", None)
        if lj and same_video(lj[0], url) and time.time() - lj[1] < 1800:
            return self.stream_ready(0, url, lj[2])        # 붙여넣을 때 미리 받아 둔 정보(또는 방금 연 영상)
        self.pf_timer.stop()
        if not (self.pf and same_video(self.pf_url, url)):  # 미리 확인 중이 아니면 지금 시작 (상주 yt-dlp 우선)
            self.start_prefetch(url)
        if self.pf and same_video(self.pf_url, url):       # 끝나길 기다렸다가 바로 열기
            self.pf_url = url
            self.pf_wait = True
            self.proc = self.pf
            self.busy("영상 정보 확인 중", 0.0, 0.35, max(1.0, 3.0 - (time.time() - self.pf_t0)))
            return
        self.run_ytdlp(info_args(url, fast=False), "영상 정보 확인 중", lambda code: self.stream_ready(code, url), 0.0, 0.35, 4.0,
                       keep_bar=True)

    def run_ytdlp(self, args, label, on_done, lo=0.0, hi=1.0, est=8.0, keep_bar=False):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.dl_output)
        self.dl_tail, self.dl_lines = [], []

        def fin(code, _s):
            self.proc = None
            self.idle(keep_bar=keep_bar and code == 0)
            on_done(code)
        self.proc.finished.connect(fin)
        self.busy(label, lo, hi, est, keep=lo > 0)
        self.proc.start(*ytdlp_cmd(args))

    def dl_output(self):
        if not self.proc:
            return
        txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in txt.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("{"):
                self.dl_lines.append(line)
                continue
            self.dl_tail = (self.dl_tail + [line])[-15:]
            m = re.search(r"\[download\]\s+([\d.]+)%", line)
            if m:
                self.busy_pct = float(m.group(1))

    def dl_fail(self, code, what="받기"):
        log = "\n".join(self.dl_tail)
        hint = ""
        if "Sign in to confirm" in log or "bot" in log.lower():
            hint = " → 유튜브가 봇 확인을 요구합니다. 잠시 후 다시 시도하세요."
        elif "JavaScript" in log or "challenge" in log:
            hint = " → JS 런타임 필요 (winget install DenoLand.Deno)"
        elif "Requested format" in log:
            hint = " → py -3 -m pip install -U yt-dlp 후 다시 시도"
        self.set_status(f"{what} 실패: " + (self.dl_tail[-1] if self.dl_tail else f"코드 {code}") + hint, "err")

    def url_changed(self, text):
        """주소를 붙여넣으면 t= 값을 시작 칸에 (없으면 0) + 영상 정보를 미리 확인해 [열기]를 누르면 바로 열리게"""
        t = url_time(text.strip()) if is_url(text.strip()) else None
        if is_url(text.strip()):
            self.ed_start.setText(fmt_t(t).removesuffix(".00") if t else "0")
            self.pf_timer.start(350)

    def start_prefetch(self, url=None, force_proc=False):
        url = url or self.ed_url.text().strip()
        if not (is_url(url) and video_id(url)) or not has_ytdlp() or (self.proc and self.proc is not self.pf):
            return
        lj = getattr(self, "last_j", None)
        if (lj and same_video(lj[0], url) and time.time() - lj[1] < 1800) or \
                (self.pf and same_video(self.pf_url, url) and not force_proc):
            return
        if self.pf:                                      # 다른 주소를 확인 중이었으면 그만
            old, self.pf = self.pf, None
            old.finished.disconnect()
            old.kill()
        args = info_args(url, fast=not force_proc)       # 1차: 빠른 방식(상주 yt-dlp 우선), 2차: 기본 방식(새 프로세스·업데이트본)
        job = None if force_proc else self.ysrv.request(args, self)
        if job is None:
            job = proc_info_job(args, self)
        job.fast = not force_proc and (bool(FAST_CLIENT) or job.via == "server")
        job.finished.connect(lambda code, _s, jb=job: self.prefetch_done(jb, url, code))
        wait = self.pf_wait if force_proc else False
        self.pf, self.pf_url, self.pf_wait = job, url, wait
        if not force_proc:
            self.pf_t0 = time.time()
        if wait:
            self.proc = job

    def prefetch_done(self, job, url, code):
        if job is not self.pf:
            return
        self.pf = None
        j = None
        for ln in job.lines:
            if ln.startswith("{"):
                try:
                    j = json.loads(ln)
                except ValueError:
                    pass
        ok = bool(code == 0 and j)
        if not ok and getattr(job, "fast", False):       # 빠른 방식 실패 → 기본 방식·업데이트된 yt-dlp(새 프로세스)로 한 번 더
            if self.pf_wait:
                self.proc = None
            return self.start_prefetch(url, force_proc=True)
        if ok:
            self.last_j = (url, time.time(), j, time.time())
            self.start_probe(j)
            self.fetch_thumb(j)
        waiting, self.pf_wait = self.pf_wait, False
        if waiting:                                      # [열기]를 누르고 기다리던 중
            self.proc = None
            self.dl_tail = [ln for ln in job.lines if not ln.startswith("{")][-15:]
            self.idle(keep_bar=ok)
            self.stream_ready(code if j else (code or 1), url, j)

    def clipboard_changed(self):
        if not self.st.get("clip_watch", True):
            return
        txt = (QApplication.clipboard().text() or "").strip()
        if len(txt) > 300 or not is_url(txt) or not video_id(txt):
            return
        if self.src and same_video(self.src, txt):
            return
        QTimer.singleShot(150, lambda u=txt: self.start_prefetch(u))

    def fetch_thumb(self, j):
        """정보에 있는 썸네일을 받아 두기 (스트림 연결을 기다리는 동안 먼저 표시)"""
        import threading
        vid, turl = j.get("id"), j.get("thumbnail")
        if not turl or (self.thumb and self.thumb[0] == vid):
            return
        box = {}

        def get():
            import urllib.request
            try:
                with urllib.request.urlopen(urllib.request.Request(turl, headers={"User-Agent": "Mozilla/5.0"}), timeout=4) as r:
                    box["data"] = r.read(2_000_000)
            except Exception:             # noqa: BLE001 - 썸네일은 없어도 됨
                pass
        th = threading.Thread(target=get, daemon=True)
        th.start()

        def done():
            if th.is_alive():
                return QTimer.singleShot(100, done)
            if box.get("data"):
                img = QImage.fromData(box["data"])
                if not img.isNull():
                    self.thumb = (vid, img)
                    if self.mode == "stream" and not self.got_frame and self.src and video_id(self.src) == vid:
                        self.view.show_image(img)
        QTimer.singleShot(100, done)

    def start_probe(self, j):
        """정보를 받자마자 스트림 주소가 열렸는지 확인 시작 ([열기]를 누를 즈음이면 이미 확인돼 있음)"""
        import threading
        furl = j.get("url") if j else None
        if not furl or not furl.startswith("http"):
            return
        if self.probe and self.probe.get("url") == furl:
            return
        if self.probe:
            self.probe["stop"] = True
        self.probe = {"url": furl, "ok": False}
        threading.Thread(target=probe_stream, args=(furl, j.get("http_headers"), self.probe), daemon=True).start()

    def stream_ready(self, code, url, j=None):
        for line in ([] if j else self.dl_lines):
            try:
                j = json.loads(line)
                break
            except ValueError:
                pass
        if code != 0 or not j:
            return self.dl_fail(code, "스트리밍 준비")
        lj = getattr(self, "last_j", None)
        t_got = lj[3] if lj and same_video(lj[0], url) and lj[2] is j else time.time()   # 주소를 받은 시각
        self.last_j = (url, time.time(), j, t_got)
        _u, start, length = getattr(self, "load_req", (url, 0.0, 0))
        dur = float(j.get("duration") or 0)
        if dur and start >= dur:
            self.ed_start.setFocus()
            return self.set_status(f"시작 시간이 영상 길이({fmt_t(dur)})보다 깁니다", "warn")
        self.load_j = j
        if self.pending is None and (start > 0 or length > 0):
            self.pending = (start, start + length if length > 0 else None)   # [시작]·[길이] → 처음 IN/OUT
        furl = j.get("url") or next((f.get("url") for f in (j.get("requested_formats") or []) if f.get("url")), None)
        if not furl:
            return self.fallback_preview(url)
        self.src_maxh = max([int(f.get("height") or 0) for f in (j.get("formats") or [])] + [int(j.get("height") or 0)])
        self.q_reason = "미리보기는 빨리 열리도록 저화질 스트림 (저장은 저장 화질로 따로 받음)"
        info = {"w": int(j.get("width") or 1280), "h": int(j.get("height") or 720), "dur": dur,
                "fps": float(j.get("fps") or 30), "audio": True}
        self.fell_back = False
        self.stream_url, self.stream_tries, self.stream_t0, self.retry_wait = QUrl(furl), 0, time.time(), False
        self.start_probe(j)                               # 주소가 열리는 순간(403이 풀린 순간) 바로 연결
        pr = self.probe if self.probe and self.probe.get("url") == furl else None
        self.start_media("stream", url, self.stream_url, info, j.get("title") or video_id(url) or url,
                         gate=(lambda p=pr: p is None or p.get("ok")))
        QTimer.singleShot(15000, lambda u=url: self.stream_watchdog(u))

    def retry_stream(self):
        """스트림 첫 연결 실패 → 잠깐 뒤 다시. 정해 둔 횟수를 넘으면 미리보기본 받기로"""
        if self.mode != "stream" or self.fell_back or self.got_frame or not getattr(self, "stream_url", None):
            return False
        if getattr(self, "retry_wait", False):          # 한 번의 실패에 오류 신호가 두 번(errorOccurred·InvalidMedia) 옴
            return True
        if self.stream_tries >= len(STREAM_RETRY):
            return False
        pr = self.probe
        if pr and pr.get("ok") and pr.get("blocked") and self.stream_url and pr.get("url") == self.stream_url.toString():
            return False                                  # 확인해 보니 6초 내내 막혀 있었음 → 다시 시도해도 소용없음
        self.retry_wait = True
        gap = STREAM_RETRY[self.stream_tries]
        self.stream_tries += 1
        self.status.setText(f"스트리밍 연결 중 (다시 시도 {self.stream_tries}/{len(STREAM_RETRY)})")
        src, u = self.src, self.stream_url

        def again():
            self.retry_wait = False
            if self.src == src and self.mode == "stream" and not self.fell_back and not self.got_frame and self.player:
                self.player.setSource(QUrl())
                self.seek_on_load = self.seek_on_load if self.seek_on_load is not None else self.tl.a
                self.player.setSource(u)
                self.player.setPosition(self.seek_on_load)
                self.player.pause()                     # 멈춘 상태로 첫 화면을 띄움
        QTimer.singleShot(int(gap * 1000), again)
        return True

    def ask_full_load(self, dur, s, e):
        """스트리밍이 막혀 미리보기본을 받아야 하는데 영상이 길 때: 구간만 받을지 전체를 받을지. True = 전체"""
        box = QMessageBox(self)
        box.setWindowTitle("미리보기 받기")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"스트리밍으로 바로 열 수 없어 미리보기(360p)를 받아야 합니다.\n"
                    f"{fmt_t(dur).split('.')[0]} 길이라 전체를 받으면 오래 걸려요.")
        box.setInformativeText(f"· 한두 장면만 필요하면  →  구간만: {fmt_t(s).split('.')[0]}부터 {int(e - s)}초만 받기\n"
                               "· 여러 장면을 자를 거면  →  전체: 한 번만 기다리면 계속 자를 수 있어요\n"
                               "  (구간 위치는 위쪽 [시작]·[길이]로 정합니다)")
        box.setStyleSheet("QLabel#qt_msgbox_label, QLabel#qt_msgbox_informativelabel { min-width: 500px; }")  # 줄이 어색하게 꺾이지 않게
        part = box.addButton("구간만 받기", QMessageBox.ButtonRole.AcceptRole)
        full = box.addButton("전체 받기", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(part)
        box.setEscapeButton(cancel)                       # 창을 닫거나 Esc = 취소 (아무것도 받지 않음)
        box.exec()
        c = box.clickedButton()
        return True if c is full else (False if c is part else None)

    def flash_load_fields(self):
        hl = f"border: 2px solid {C_WARN};"
        for w in (self.ed_start, self.sp_len):
            w.setStyleSheet(hl)
        self.ed_start.setFocus()
        self.ed_start.selectAll()
        QTimer.singleShot(4000, lambda: [w.setStyleSheet("") for w in (self.ed_start, self.sp_len)])

    def load_section(self, url, j, s, e):
        """스트리밍이 막힌 긴 영상: 시작~끝 구간만 360p로 받아 미리보기 (타임라인·IN/OUT은 원본 시간 기준, 내보내기는 저장 화질로 다시 받음)"""
        CACHE.mkdir(parents=True, exist_ok=True)
        key = cache_key(url, s, e, "p360")
        out = CACHE / f"{key}.mp4"
        title = j.get("title") or video_id(url) or url
        self.src_maxh = max([int(f.get("height") or 0) for f in (j.get("formats") or [])] + [int(j.get("height") or 0)])

        def go(code=0):
            if not out.exists():
                return self.dl_fail(code, "구간 불러오기")
            info = probe(self.ff, out)
            self.q_reason = f"스트리밍이 막혀 {fmt_t(s)} – {fmt_t(e)} 구간만 360p로 받음"
            self.fell_back = True                 # 로컬 파일이라 스트리밍 감시 불필요
            if self.pending and self.pending[0] is not None and s <= self.pending[0] <= e:
                pass
            else:
                self.pending = None
            self.start_media("stream", url, QUrl.fromLocalFile(str(out)), info, title, badge="SECTION", offset=s)
            self.set_status(f"{fmt_t(s)} – {fmt_t(e)} 구간을 불러왔습니다 (원본 길이 {fmt_t(float(j.get('duration') or 0)).split('.')[0]})", "ok")
        if out.exists():
            return go()
        js, jsargs = js_runtime()
        self.run_ytdlp(ytdlp_args(url, s, e, 360, CACHE / f"{key}.%(ext)s", self.ffdir, jsargs),
                       f"미리보기 구간 받는 중  {fmt_t(s)} – {fmt_t(e)}", go, 0.35, 1.0, max(5.0, (e - s) / 10))

    def stream_watchdog(self, url):
        if self.mode == "stream" and self.src == url and not self.got_frame and not self.fell_back:
            self.fallback_preview(url)

    def fallback_preview(self, url):
        """스트리밍이 안 될 때: 360p 미리보기본을 받아서 재생 (내보내기는 그대로 원본 화질 구간 받기)"""
        if self.proc:
            return
        self.fell_back = True
        if self.player:
            self.player.stop()
        if self.tl.b > self.tl.a and self.src == url:
            self.pending = (self.tl.a / 1000, self.tl.b / 1000)
        j = getattr(self, "load_j", None) or {}
        dur = float(j.get("duration") or self.info.get("dur") or 0)
        _u, start, length = getattr(self, "load_req", (url, 0.0, 0))
        if length > 0 or dur > LONG_VIDEO:              # 긴 영상은 [시작] 근처만 받을지 물음, [길이]를 정했으면 바로 그 구간
            s = min(start, max(0.0, dur - 1)) if dur else start
            e = min(s + (length or 60), dur) if dur else s + (length or 60)
            choice = False if length > 0 else self.ask_full_load(dur, s, e)
            if choice is None:
                if self.player:
                    self.player.stop()
                self.end_buffer()
                self.prog.stop()
                return self.set_status("취소했습니다 — 다시 [열기]를 누르면 스트리밍부터 다시 시도합니다", "warn")
            if choice is False:
                self.pending = (s, s + length if length > 0 else None) if self.pending is None else self.pending
                return self.load_section(url, j, s, e)
        CACHE.mkdir(parents=True, exist_ok=True)
        key = f"{video_id(url) or safe(url, 40)}_preview360"
        out = CACHE / f"{key}.mp4"
        title = self.lb_title.text()

        def go(code=0):
            if out.exists():
                self.q_reason = "스트리밍이 막혀 360p 미리보기본으로 재생 중"
                self.start_media("stream", url, QUrl.fromLocalFile(str(out)), probe(self.ff, out), title, badge="PREVIEW")
            else:
                self.dl_fail(code, "미리보기 받기")
        if out.exists():
            return go()
        js, jsargs = js_runtime()
        self.run_ytdlp(ytdlp_args(url, None, None, 360, CACHE / f"{key}.%(ext)s", self.ffdir, jsargs),
                       "스트리밍이 막혀 360p 미리보기를 받는 중", go, 0.35, 1.0, 40.0)

    def install_ytdlp(self):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)

        def done(code, _s):
            self.proc = None
            self.idle()
            importlib.invalidate_caches()
            if code == 0 and has_ytdlp():
                self.load_url()
            else:
                self.set_status("yt-dlp 설치 실패: py -3 -m pip install -U \"yt-dlp[default]\" yt-dlp-ejs", "err")
        self.proc.finished.connect(done)
        self.busy("yt-dlp 설치 중 (처음 한 번)")
        self.proc.start(sys.executable, ["-m", "pip", "install", "-U", "yt-dlp[default]", "yt-dlp-ejs"])

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "영상 열기", self.folder, "Videos (*.mp4 *.mkv *.mov *.avi *.webm *.m4v)")
        if path:
            self.load_file(path)

    def load_clip(self, path):
        """저장된 클립을 편집 소스로: 그 클립의 보스·메모를 되살리고 크롭은 전체로 시작"""
        if not path or not Path(path).exists() or self.proc:
            return
        self.clips.stop()
        meta = self.st["clips"].get(str(path)) or {}
        boss = meta.get("boss") or next((b for b, d in self.st["boss_dirs"].items()
                                         if Path(d) == Path(path).parent), "")
        if boss:
            self.cb_boss.setCurrentText(boss)
        self.folder = str(Path(path).parent)
        if meta.get("name") is not None:
            self.ed_name.setText(meta.get("name", ""))
        self.update_outname()
        info = probe(self.ff, path) if self.ff else {"w": 0}
        if not info["w"]:
            return self.set_status("클립 정보를 읽지 못했습니다: " + str(path), "err")
        self.start_media("file", str(path), QUrl.fromLocalFile(str(path)), info, Path(path).name, badge="CLIP", crop=[0, 0, 1, 1])
        src = meta.get("src")
        tail = f"  ·  원본 {fmt_t(meta['a'])}–{fmt_t(meta['b'])}" if src and meta.get("a") is not None else ""
        self.set_status("저장된 클립을 불러왔습니다 — 다시 잘라 저장하면 다음 번호로 저장됩니다" + tail, "ok")

    def load_file(self, path, *_):
        if not self.ff:
            return self.set_status("ffmpeg 없음: py -3 -m pip install imageio-ffmpeg", "err")
        info = probe(self.ff, path)
        if not info["w"]:
            return self.set_status("영상 정보를 읽지 못했습니다: " + path, "err")
        self.start_media("file", path, QUrl.fromLocalFile(path), info, Path(path).name)

    def start_media(self, mode, src, media, info, title, badge=None, crop=None, offset=0.0, delay=0.0, gate=None):
        """mode: file = 로컬 파일에서 바로 자름 / stream = 유튜브(내보낼 때 구간만 저장 화질로 받음)
        offset: 구간만 불러온 경우 그 구간의 원본 시작 시간(초). 타임라인 0 = 원본 offset초"""
        self.mode, self.src, self.info, self.offset = mode, src, info, float(offset)
        self.src_url = src if mode == "stream" else ""
        self.got_frame = False
        self.view.img = None
        self.view.set_video_size(info["w"], info["h"])
        self.view.overlay.set_norm(crop or self.st["crop"])
        dur = int(info["dur"] * 1000)
        self.tl.offset = self.offset
        self.tl.set_dur(dur)
        self.tl.pos = 0
        a, b = 0, dur
        if self.pending:
            ps, pe = self.pending
            if ps is not None:
                ps -= self.offset
                pe = pe - self.offset if pe is not None else None
                a = int(min(max(ps, 0), info["dur"]) * 1000)
                b = int(min(pe if pe is not None else ps + 8, info["dur"]) * 1000)
            self.pending = None
        elif mode == "stream":
            b = min(dur, 8000)
        self.set_range(a, max(b, a + 50))
        if dur > 90000:
            self.tl.fit_range()
        self.seek_on_load = a
        if self.player:
            def go():
                if self.src == src and self.mode == mode:
                    self.player.setSource(media)
                    self.player.setPosition(a)
                    self.player.pause()
            self.player.setSource(QUrl())
            if mode == "stream" and self.thumb and video_id(src or "") == self.thumb[0]:
                self.view.show_image(self.thumb[1])       # 첫 화면이 올 때까지 썸네일
            if gate is not None and not gate():          # 열릴 때까지 50ms마다 확인 (최대 7초, 그 뒤엔 그냥 시도)
                t_gate = time.time()

                def poll():
                    if self.src != src:
                        return
                    if gate() or time.time() - t_gate > 7:
                        return go()
                    self.status.setText("스트리밍 연결 중")
                    QTimer.singleShot(50, poll)
                QTimer.singleShot(50, poll)
            else:
                QTimer.singleShot(int(delay * 1000), go) if delay > 0.05 else go()
        is_http = media.scheme().startswith("http")
        if is_http:
            self.begin_buffer()
        elif self.prog.isVisible() and not self.proc:
            self.prog.finish()
        self.lb_badge.setText(badge or ("STREAM" if is_http else ("FILE" if mode == "file" else "PREVIEW")))
        self.lb_badge.show()
        self.lb_title.setText(title)
        self.lb_title.setStyleSheet(f"color:{TEXT}; font-weight:600;")
        self.lb_meta.setText(f"{info['w']}×{info['h']}  ·  {info['fps']:.0f}fps")
        self.update_quality()
        self.lb_dur.setText("/ " + fmt_t(self.offset + info["dur"]))
        self.lb_now.setText(fmt_t(self.offset + a / 1000))
        self.set_status("불러옴 — 구간을 고르고 내보내세요 (I / O)", "ok")
        self.set_enabled_edit(True)
        self.view.setFocus()

    def update_quality(self):
        """미리보기 화질이 저장 화질보다 낮으면 뷰어 위에 분명히 표시"""
        if self.mode != "stream" or not self.info.get("h"):
            self.lb_q.hide()
            return
        ph, save_h = int(self.info["h"]), int(self.cb_h.currentText())
        maxh = getattr(self, "src_maxh", 0) or save_h
        target = min(save_h, maxh)
        if ph < target and ph < 720:
            self.lb_q.setObjectName("qok")
            self.lb_q.setText(f"미리보기 {ph}p (빠른 로드)  ·  저장은 {target}p로 받습니다")
            self.lb_q.setToolTip(getattr(self, "q_reason", "") + f"\n원본 최고 화질: {maxh}p · 크롭 위치는 같은 비율로 적용됩니다")
        elif maxh < save_h:
            self.lb_q.setObjectName("qwarn")
            self.lb_q.setText(f"⚠ 원본 최고 화질이 {maxh}p  ·  저장도 {maxh}p")
            self.lb_q.setToolTip("유튜브에 올라온 원본 자체가 저화질입니다")
        else:
            self.lb_q.setObjectName("qok")
            self.lb_q.setText(f"미리보기 {ph}p  ·  저장 {target}p")
            self.lb_q.setToolTip("")
        self.lb_q.style().unpolish(self.lb_q)
        self.lb_q.style().polish(self.lb_q)
        self.lb_q.show()

    # ---------------- 재생
    def begin_buffer(self):
        """스트리밍 연결~첫 화면까지: 진행 바 0.35~1 (플레이어 버퍼 진행률 + 예상 시간)"""
        self.buffering, self.buf_t0 = True, time.time()
        if not self.prog.isVisible():
            self.prog.start()
            self.prog.set_target(0.35)
        self.status.setText("스트리밍 연결 중")
        self.buf_timer = getattr(self, "buf_timer", None) or QTimer(self)
        try:
            self.buf_timer.timeout.disconnect()
        except TypeError:
            pass
        self.buf_timer.timeout.connect(self.buffer_tick)
        self.buf_timer.start(150)

    def buffer_tick(self):
        if not getattr(self, "buffering", False):
            return self.buf_timer.stop()
        el = time.time() - self.buf_t0
        bp = self.player.bufferProgress() if self.player else 0.0
        k = max(bp, 0.9 * (1 - math.exp(-el / 5.0)))
        self.prog.set_target(0.35 + 0.65 * k)
        if self.got_frame or el > 30:
            self.end_buffer()

    def end_buffer(self):
        if getattr(self, "buffering", False):
            self.buffering = False
            self.buf_timer.stop()
            if not self.proc:
                self.prog.finish()
            if self.got_frame and self.status.text().startswith("스트리밍 연결 중"):
                self.set_status("불러옴 — 구간을 고르고 내보내세요 (I / O)", "ok")

    def on_frame(self, frame):
        img = frame.toImage()
        if not img.isNull():
            self.got_frame = True
            self.view.show_image(img)

    def on_error(self, _e, msg):
        if self.mode == "stream" and not self.fell_back:
            if self.retry_stream():
                return
            return self.fallback_preview(self.src)
        self.set_status("재생 오류: " + msg, "err")

    def on_pos(self, pos):
        if time.time() - getattr(self, "_seek_t", 0) < 0.5 and abs(pos - getattr(self, "_seek_to", pos)) > 1500:
            return                              # 이동 직후 늦게 도착한 이전 위치 값 → 무시 (재생 헤드 깜빡임 방지)
        self.tl.pos = pos
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if playing and not self.tl.drag:
            self.tl.follow()
        self.tl.update()
        self.lb_now.setText(fmt_t(self.offset + pos / 1000))
        last, self._last_pos = getattr(self, "_last_pos", 0), pos
        # 구간 끝을 '지나갈 때만' 되감기 → 화살표로 구간 밖을 둘러볼 때는 그 자리에서 계속 재생
        natural = 0 <= pos - last < 1500 and time.time() - getattr(self, "_seek_t", 0) > 0.3   # 재생으로 흘러온 값만
        if playing and self.chk_loop.isChecked() and natural and last < self.tl.b <= pos:
            # 되감은 직후 0.4초 안에 오는 옛 위치 값(되감기 전 위치)은 무시 → 이중 되감기·끊김 방지
            if time.time() - getattr(self, "_loop_t", 0) > 0.4:
                self._loop_t = self._seek_t = time.time()
                self._last_pos = self._seek_to = self.tl.a
                self.player.setPosition(self.tl.a)

    def on_dur(self, d):
        if d > 0 and abs(d - self.tl.dur) > 500 and not self.info.get("dur"):
            self.tl.set_dur(d)

    def on_state(self, s):
        playing = s == QMediaPlayer.PlaybackState.PlayingState
        if playing:
            self.clips.pause_video()          # 영상 두 개를 동시에 디코딩하면 미리보기 반복이 끊김 → 한 번에 하나만
        self.b_play.setIcon(icon("pause" if playing else "play", "white", 20))

    def on_media(self, s):
        if s in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia) and self.seek_on_load is not None:
            self.player.setPosition(self.seek_on_load)
            self.seek_on_load = None
        elif s == QMediaPlayer.MediaStatus.InvalidMedia and self.mode == "stream" and not self.fell_back:
            if not self.retry_stream():
                self.fallback_preview(self.src)
        if s == QMediaPlayer.MediaStatus.EndOfMedia and self.chk_loop.isChecked():
            self._last_pos = self.tl.a
            self.player.setPosition(self.tl.a)
            self.player.play()

    def toggle_play(self):
        if not self.player or not self.src:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        pos = self.player.position()
        if self.chk_loop.isChecked() and (pos < self.tl.a or pos >= self.tl.b - 30):
            self.player.setPosition(self.tl.a)
            self._last_pos = self.tl.a
        self.player.play()

    def step(self, ms):
        if not self.player or not self.src:
            return
        if abs(ms) == 1:
            ms = ms * 1000 / (self.info.get("fps") or 30)
            self.player.pause()
        self.seek_to(int(self.player.position() + ms))

    def go_time(self, t):
        """왼쪽 아래 시간칸: 그 지점으로 이동 + 주변을 구간으로 (지금 구간 길이 유지, 없으면 8초, 앞 2초 여유)"""
        self.view.setFocus()
        if t is None:
            return self.set_status("시간 형식: 1:23 · 83 · 1분23초 · 1 23", "warn")
        if not self.player or not self.src:
            return
        dur = self.tl.dur
        ms = int((t - self.offset) * 1000)
        note = ""
        if ms < 0 or ms > dur:
            note = "  ·  불러온 범위 밖이라 가장 가까운 곳으로" if self.offset else "  ·  영상 길이 밖이라 가장 가까운 곳으로"
            ms = min(max(ms, 0), dur)
        L = self.tl.b - self.tl.a
        if not (1000 <= L <= 60000) or (self.tl.a <= 0 and self.tl.b >= dur):
            L = 8000
        L = min(L, dur)
        a = min(max(ms - 2000, 0), max(0, dur - L))
        self.set_range(a, min(dur, a + L))
        self.seek_to(ms)
        self.tl.fit_range()
        o = self.offset
        self.set_status(f"{fmt_t(o + ms / 1000)}로 이동  ·  구간 {fmt_t(o + self.tl.a / 1000)} ~ {fmt_t(o + self.tl.b / 1000)}"
                        f"  (I / O로 조정){note}", "warn" if note else "ok")

    def seek_to(self, ms):
        if self.player and self.src:
            ms = int(min(max(ms, 0), self.tl.dur))
            self.player.setPosition(ms)
            self._last_pos, self._seek_to, self._seek_t = ms, ms, time.time()
            self.tl.pos = ms
            self.tl.update()
            self.lb_now.setText(fmt_t(self.offset + ms / 1000))

    def sound_toggled(self, on):
        self.st["preview_sound"] = on
        save_settings(self.st)
        self.chk_snd.setIcon(icon("sound" if on else "mute", TEXT, 20))
        if getattr(self, "player", None):
            self.audio.setMuted(not on)

    # ---------------- 구간
    def set_range(self, a, b):
        self.tl.a, self.tl.b = int(a), int(b)
        self.tl.update()
        self.range_changed(self.tl.a, self.tl.b)

    def range_changed(self, a, b):
        self.ed_a.setText(fmt_t(self.offset + a / 1000))
        self.ed_b.setText(fmt_t(self.offset + b / 1000))
        self.lb_len.setText(f"{(b - a) / 1000:.2f}s")
        self.update_outname()

    def mark_a(self):
        if self.player and self.src:
            p = self.player.position()
            self.set_range(min(p, self.tl.b - 50), self.tl.b if p < self.tl.b - 50 else min(self.tl.dur, p + 3000))

    def mark_b(self):
        if self.player and self.src:
            p = self.player.position()
            self.set_range(self.tl.a if p > self.tl.a + 50 else max(0, p - 3000), max(p, self.tl.a + 50))

    def times_typed(self):
        a, b = parse_t(self.ed_a.text()), parse_t(self.ed_b.text())
        if a is None or b is None or b <= a:
            self.range_changed(self.tl.a, self.tl.b)
            return self.set_status("시간 형식: 1:23.45 또는 83.45  (끝 > 시작)", "warn")
        da, db = (a - self.offset) * 1000, (b - self.offset) * 1000
        self.set_range(max(0, da), min(self.tl.dur, db))
        self.seek_to(self.tl.a)

    # ---------------- 크롭
    def crop_changed(self):
        if not self.info.get("w"):
            return
        c = crop_px(self.view.overlay.norm(), self.info["w"], self.info["h"])
        self.lb_crop.setText("전체 화면 (크롭 없음)" if not c else f"{c[2]} × {c[3]}   @ {c[0]}, {c[1]}")

    def crop_full(self):
        self.view.overlay.set_norm([0, 0, 1, 1])

    # ---------------- 저장 폴더 / 이름
    def boss_changed(self, boss):
        known = self.st["boss_dirs"].get(boss.strip())
        if known:
            self.folder = known
        self.update_outname()

    def boss_confirmed(self):
        """보스 이름을 확정하면(Enter·포커스 이동·목록 선택) 바로 기억: 목록·마지막 보스·이 보스의 폴더"""
        boss = self.cb_boss.currentText().strip()
        if not boss:
            return
        remember_boss(self.st, boss, self.st["boss_dirs"].get(boss) or self.folder)
        save_settings(self.st)
        if self.cb_boss.findText(boss) < 0:
            self.cb_boss.blockSignals(True)
            self.cb_boss.insertItem(0, boss)
            self.cb_boss.setCurrentText(boss)
            self.cb_boss.blockSignals(False)
        self.update_outname()

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "저장 폴더", self.folder)
        if d:
            self.folder = d
            remember_boss(self.st, self.cb_boss.currentText(), d)
            save_settings(self.st)
            self.update_outname()

    # ---------------- 캐시 / yt-dlp 업데이트
    def update_cache_label(self):
        self.lb_cache.setText(fmt_size(dir_size(CACHE)))
        self.lb_cache.setToolTip(str(CACHE))
        n, size = self.cleaned
        self.lb_auto.setText("실행할 때마다 3일 지난 캐시는 자동 삭제" +
                             (f"  ·  이번 실행: {n}개 {fmt_size(size)} 삭제" if n else "  ·  이번 실행: 지울 것 없음"))

    def first_run_cache(self):
        box = QMessageBox(self)
        box.setWindowTitle("캐시 폴더")
        box.setText("미리보기와 받은 구간을 임시로 둘 캐시 폴더를 정합니다.")
        warn = ("\n\n※ 문서 폴더가 OneDrive와 동기화되고 있어 캐시 영상이 업로드될 수 있습니다. 다른 폴더를 권장합니다."
                if "onedrive" in str(DEFAULT_CACHE).lower() else "")
        box.setInformativeText(f"기본 위치:\n{DEFAULT_CACHE}\n\n실행할 때마다 3일 지난 파일은 자동으로 지워지고, 오른쪽 '캐시 > 비우기'로 언제든 비울 수 있습니다.{warn}")
        use = box.addButton("기본 위치 사용", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("다른 폴더 선택…", QMessageBox.ButtonRole.ActionRole)
        box.setDefaultButton(use)
        box.exec()
        d = "" if box.clickedButton() is use else QFileDialog.getExistingDirectory(self, "캐시 폴더", str(LOCAL))
        self.set_cache_dir(d or str(DEFAULT_CACHE))
        info = QMessageBox(self)
        info.setWindowTitle("캐시 폴더 지정됨")
        info.setText(f"캐시 폴더:\n{CACHE}")
        info.setInformativeText("· 실행할 때마다 3일 지난 캐시 파일은 자동으로 지워집니다.\n"
                                "· 오른쪽 패널 아래 '캐시' 줄에서 크기 확인, [비우기], 폴더 변경·열기를 할 수 있습니다.\n"
                                "· 저장한 클립은 캐시가 아니라 저장 폴더에 있어 지워지지 않습니다.")
        info.exec()
        self.set_status(f"캐시 폴더: {CACHE}  ·  3일 지난 파일은 실행할 때 자동 삭제", "ok")

    def set_cache_dir(self, d):
        set_cache(d)
        CACHE.mkdir(parents=True, exist_ok=True)
        self.st["cache_dir"] = str(CACHE)
        save_settings(self.st)
        self.update_cache_label()
        if hasattr(self, "clips"):
            self.clips.refresh()

    def pick_cache(self):
        old = CACHE
        d = QFileDialog.getExistingDirectory(self, "캐시 폴더", str(CACHE if CACHE.exists() else LOCAL))
        if d and Path(d) != old:
            self.set_cache_dir(d)
            left = dir_size(old)
            self.set_status(f"캐시 폴더: {CACHE}" + (f"   ·  이전 폴더에 {fmt_size(left)} 남아 있음 ({old})" if left else ""), "ok")

    def clear_cache(self):
        if self.proc:
            return self.set_status("받기·내보내기가 끝난 뒤 비울 수 있습니다", "warn")
        n = dir_size(CACHE)
        if not n:
            return self.set_status("캐시가 비어 있습니다")
        if QMessageBox.question(self, "캐시 비우기", f"캐시 {fmt_size(n)}를 지울까요?\n{CACHE}\n\n저장한 클립은 지워지지 않습니다.") \
                != QMessageBox.StandardButton.Yes:
            return
        if self.mode != "stream" and self.src and CACHE in Path(self.src).parents and self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        if hasattr(self, "clips"):
            self.clips.stop()
        for f in sorted(CACHE.rglob("*"), key=lambda x: -len(x.parts)):
            try:
                f.unlink() if f.is_file() else f.rmdir()
            except OSError:
                pass
        left = dir_size(CACHE)
        self.update_cache_label()
        if hasattr(self, "clips"):
            self.clips.refresh()
        self.set_status(f"캐시 {fmt_size(n - left)} 비움" + (f"   ·  사용 중인 {fmt_size(left)}는 남김" if left else ""), "ok")

    def update_ytdlp_label(self):
        v = self.st.get("ytdlp_ver", "")
        src = "자동 업데이트" if (not FROZEN or YTDLP_EXE.exists() or (HERE / "yt-dlp.exe").exists()) else "내장본"
        self.lb_ytdlp.setText(f"yt-dlp {v}  ·  {src}" if v else f"yt-dlp  ·  {src}")
        self.lb_ytdlp.setToolTip("하루 한 번 시작할 때 최신 버전을 확인합니다")

    def auto_update_ytdlp(self, force=False):
        """하루 한 번 yt-dlp를 최신으로: exe는 공식 yt-dlp.exe 받기/-U, 파이썬은 pip -U (조용히 백그라운드)"""
        if self.upd or (not force and time.time() - self.st.get("ytdlp_checked", 0) < 86400):
            return
        if FROZEN:
            prog, args = sys.executable, ["--update-ytdlp", str(YTDLP_EXE)]
        elif has_ytdlp():
            prog, args = sys.executable, ["-m", "pip", "install", "-q", "-U", "yt-dlp[default]", "yt-dlp-ejs"]
        else:
            return
        self.upd = QProcess(self)
        self.upd.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)

        def done(code, _s):
            self.upd = None
            if code != 0:
                return
            prog2, a2 = ytdlp_cmd(["--version"])
            try:
                v = subprocess.run([prog2, *a2], capture_output=True, text=True, timeout=60, creationflags=NOWIN).stdout.strip()
            except Exception:
                v = ""
            old = self.st.get("ytdlp_ver", "")
            self.st.update(ytdlp_checked=time.time(), ytdlp_ver=v or old)
            save_settings(self.st)
            self.update_ytdlp_label()
            if v and old and v != old and not self.proc:
                self.set_status(f"yt-dlp를 {v}로 업데이트했습니다", "ok")
        self.upd.finished.connect(done)
        self.upd.start(prog, args)

    def open_folder(self):
        Path(self.folder).mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder))

    def stem(self):
        return "_".join(x for x in (safe(self.cb_boss.currentText()), safe(self.ed_name.text())) if x) or "clip"

    def update_outname(self):
        boss = self.cb_boss.currentText().strip()
        new = bool(boss) and boss not in self.st["boss_dirs"]
        self.lb_folder.setText(self.folder + ("   · 새 보스 — 이 폴더를 기억합니다" if new else ""))
        self.lb_next.setText("→  " + next_name(self.folder, self.stem(), "mp4", not safe(self.ed_name.text())).name)
        if hasattr(self, "clips"):
            self.clips.set_folder(self.folder)

    # ---------------- 내보내기
    def export(self, kind):
        if not self.src or self.proc or not self.ff:
            return
        if self.player:
            self.player.pause()
        a, b = self.tl.a / 1000, self.tl.b / 1000
        if self.mode == "stream":                # 구간만 불러온 경우 원본 시간으로
            a, b = a + self.offset, b + self.offset
        norm = self.view.overlay.norm()
        gw = self.cb_gw.currentText()
        gw = int(gw) if gw.isdigit() else 0
        self.st.update(crop=norm, mute=self.chk_mute.isChecked(), gif_fps=self.sp_fps.value(),
                       gif_w=gw, copy_clip=self.chk_copy.isChecked(), height=self.cb_h.currentText())
        boss = self.cb_boss.currentText().strip()
        remember_boss(self.st, boss, self.folder)
        save_settings(self.st)
        if boss and self.cb_boss.findText(boss) < 0:
            self.cb_boss.insertItem(0, boss)
        job = dict(kind=kind, norm=norm, gw=gw, fps=self.sp_fps.value(), mute=self.chk_mute.isChecked(),
                   speed=self.speed(), label=self.chk_slabel.isChecked(),
                   folder=self.folder, stem=self.stem(), boss=boss, name=self.ed_name.text().strip(),
                   src=self.src if self.mode == "stream" else (self.st["clips"].get(str(self.src), {}).get("src") or str(self.src)),
                   a=round(a, 3), b=round(b, 3))
        if self.mode != "stream":
            return self.run_export(job, self.src, a, b - a, self.info)
        h = self.cb_h.currentText()
        key = cache_key(self.src, a, b, h)
        CACHE.mkdir(parents=True, exist_ok=True)
        sec = CACHE / f"{key}.mp4"

        def go(code=0):
            if not sec.exists():
                return self.dl_fail(code, "구간 받기")
            info = probe(self.ff, sec)
            self.run_export(job, sec, 0.0, min(b - a, info["dur"] or (b - a)), info)
        if sec.exists():
            return go()
        js, jsargs = js_runtime()
        self.run_ytdlp(ytdlp_args(self.src, a, b, h, CACHE / f"{key}.%(ext)s", self.ffdir, jsargs),
                       f"구간 받는 중  {fmt_t(a)} – {fmt_t(b)}  (최대 {h}p)", go)

    def run_export(self, job, src, t0, dur, info):
        crop = crop_px(job["norm"], info["w"], info["h"])
        Path(job["folder"]).mkdir(parents=True, exist_ok=True)
        out = next_name(job["folder"], job["stem"], job["kind"], not safe(job["name"]))
        k, label = job["speed"], None
        if k != 1 and job["label"]:
            w, h = out_size(crop, info)
            label = make_label_png(speed_text(k), w, h, CACHE / f"label_{w}x{h}_{k:g}.png")
        args = export_args(src, t0, dur, crop, out, job["kind"], job["mute"], info["audio"], job["fps"], job["gw"],
                           k, label, info["fps"])
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.finished.connect(lambda code, _s: self.export_done(code, out, job))
        self.busy(f"{job['kind'].upper()} 만드는 중{f'  (x{k:g})' if k != 1 else ''}  →  {out.name}")
        self.proc.start(self.ff, args)

    def export_done(self, code, out, job=None):
        log = bytes(self.proc.readAll()).decode("utf-8", "replace").strip() if self.proc else ""
        self.proc = None
        self.idle()
        if code != 0 or not out.exists():
            return self.set_status("내보내기 실패: " + (log.splitlines()[-1] if log else f"코드 {code}"), "err")
        if job:
            self.st["clips"][str(out)] = {k: job[k] for k in ("boss", "name", "src", "a", "b")}
            if len(self.st["clips"]) > 800:
                for k in list(self.st["clips"])[:200]:
                    del self.st["clips"][k]
            save_settings(self.st)
        mb = out.stat().st_size / 1048576
        msg, kind = f"저장됨  —  {out.name}  ({mb:.1f}MB)", "ok"
        if out.suffix == ".gif" and mb > 5:
            msg += "   ·  5MB 초과: 노션 업로드가 막히면 fps나 폭을 줄이세요"
            kind = "warn"
        if self.chk_copy.isChecked():
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(str(out))])
            QApplication.clipboard().setMimeData(md)
            msg += "   ·  클립보드에 복사됨"
        self.set_status(msg, kind)
        self.update_outname()
        self.clips.show_panel(True)
        self.clips.refresh(select=str(out))

    # ---------------- 키보드 / 끌어다 놓기
    def keyPressEvent(self, e):
        k, mod = e.key(), e.modifiers()
        shift = bool(mod & Qt.KeyboardModifier.ShiftModifier)
        if e.matches(QKeySequence.StandardKey.Paste):
            t = QApplication.clipboard().text().strip()
            if is_url(t):
                self.ed_url.setText(t)
                self.load_url()
            return
        if k in (Qt.Key.Key_Space, Qt.Key.Key_K):
            if k == Qt.Key.Key_K and self.player:
                self.player.pause()
            else:
                self.toggle_play()
        elif k == Qt.Key.Key_Left:            # 유튜브처럼 5초 (Shift = 1초), 재생 중이면 계속 재생
            self.step(-1000 if shift else -5000)
        elif k == Qt.Key.Key_Right:
            self.step(1000 if shift else 5000)
        elif k in (Qt.Key.Key_Comma, Qt.Key.Key_Less):      # 유튜브처럼 , . = 1프레임
            self.step(-1)
        elif k in (Qt.Key.Key_Period, Qt.Key.Key_Greater):
            self.step(1)
        elif k == Qt.Key.Key_T:
            self.lb_now.setFocus()
        elif k == Qt.Key.Key_J:
            self.step(-1000)
        elif k == Qt.Key.Key_L:
            self.step(1000)
        elif k == Qt.Key.Key_I:
            self.seek_to(self.tl.a) if shift else self.mark_a()
        elif k == Qt.Key.Key_O:
            self.seek_to(self.tl.b) if shift else self.mark_b()
        elif k == Qt.Key.Key_R:
            self.chk_loop.toggle()
        elif k == Qt.Key.Key_F:
            self.tl.fit_all() if shift else self.tl.fit_range()
        elif k == Qt.Key.Key_Home:
            self.seek_to(self.tl.a)
        elif k == Qt.Key.Key_End:
            self.seek_to(self.tl.b)
        else:
            super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() or md.hasText():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        md = e.mimeData()
        for u in md.urls():
            if u.isLocalFile():
                p = u.toLocalFile()
                if p.lower().endswith(VIDEO_EXT):
                    return self.load_file(p)
            elif u.scheme() in ("http", "https"):
                self.ed_url.setText(u.toString())
                return self.load_url()
        t = md.text().strip()
        if is_url(t):
            self.ed_url.setText(t)
            self.load_url()

    def closeEvent(self, e):
        if self.info.get("w"):
            self.st["crop"] = self.view.overlay.norm()
        self.st["height"] = self.cb_h.currentText()
        save_settings(self.st)
        if self.proc:
            self.proc.kill()
        if self.pf:
            self.pf.kill()
        self.ysrv.stop()
        if self.probe:
            self.probe["stop"] = True
        super().closeEvent(e)


def main():
    ap = argparse.ArgumentParser(description="Video Cutter v2")
    ap.add_argument("--url")
    ap.add_argument("--file")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--boss", default="")
    ap.add_argument("--name", default="")
    ap.add_argument("--crop", default="last", help="last | none | x,y,w,h (0~1 비율 또는 픽셀)")
    ap.add_argument("--gif", action="store_true")
    ap.add_argument("--mute", action="store_true")
    ap.add_argument("--height", default="1080")
    ap.add_argument("--speed", help="속도 배율 (0.5 = 절반 속도). 0.1~4, x0.5·50%% 형식도 됨")
    ap.add_argument("--speed-label", action="store_true", help="좌상단에 'x0.5 Speed' 배율표시")
    ap.add_argument("--out-dir")
    ap.add_argument("--gui", action="store_true", help="만들지 않고 그 구간을 잡아 둔 채 GUI 열기")
    a = ap.parse_args()
    if (a.url or a.file) and not a.gui:
        return run_cli(a)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    ico = next((p for p in (RES / "app.ico", HERE / "app.ico") if p.exists()), None)
    if ico:
        app.setWindowIcon(QIcon(str(ico)))
    if os.name == "nt":
        try:   # 작업 표시줄에 파이썬 아이콘 대신 이 앱 아이콘
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Supervoid.VideoCutter")
        except Exception:
            pass
    app._frame = FrameStyler(app)
    app.installEventFilter(app._frame)
    preset = None
    if a.url or a.file:
        preset = {"url": a.url, "file": a.file, "s": parse_t(a.start), "e": parse_t(a.end), "boss": a.boss, "name": a.name,
                  "speed": parse_speed(a.speed) if a.speed else None, "speed_label": a.speed_label}
    win = VideoEditor(preset)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
