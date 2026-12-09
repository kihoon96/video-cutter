# -*- coding: utf-8 -*-
"""
Video Cutter  -  유튜브 링크/로컬 영상 -> 구간 미리보기 -> 크롭 -> MP4/GIF

GUI
  py -3 Video_Cutter.py                       (또는 Video_Cutter.bat 더블클릭)
  - 위 칸에 유튜브 주소 붙여넣기 -> Enter. 주소에 t= 가 있으면 그 앞 10초~뒤 50초만 받습니다.
  - 아래 타임라인에서 시작/끝 손잡이를 끌거나 I / O 키. Space = 구간 반복 재생.
  - 화면 위 파란 사각형으로 크롭(빈 곳 드래그 = 새로 그리기, 더블클릭 = 전체).
  - 보스 이름을 고르면 그 보스의 저장 폴더가 자동으로 잡힙니다. 내보낸 파일은 클립보드에 복사됩니다.

CLI (대화로 요청할 때 Claude가 씀)
  py -3 Video_Cutter.py --url "https://youtu.be/ID" --start 1:23.5 --end 1:29 --boss 마르기트 --name 지연내려찍기 [--gif] [--crop last|none|x,y,w,h] [--mute]
  py -3 Video_Cutter.py --url ... --start ... --end ... --gui     (그 구간을 잡아 둔 채로 GUI 열기)

필요: PyQt6(QtMultimedia 포함), imageio-ffmpeg(또는 PATH의 ffmpeg), 유튜브는 yt-dlp + JS 런타임(Node 22+ 또는 Deno)
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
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
LONG_VIDEO = 300.0                        # 이보다 긴 영상을 '전체'로 열면 경고


# ============================================================ 공통 도구
def load_settings():
    d = {}
    if SETTINGS.exists():
        try:
            d = json.loads(SETTINGS.read_text(encoding="utf-8"))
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


def cache_key(url, s, e, height):
    vid = video_id(url) or safe(url, 40)
    rng = "full" if s is None else f"{int(s * 100)}-{int(e * 100)}"
    return f"{vid}_{rng}_{height}"


def export_args(src, s, dur, crop, out, kind, mute, has_audio, gif_fps=12, gif_w=720):
    """crop = (x,y,w,h) 픽셀 또는 None"""
    a = ["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{s:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
    vf = []
    if crop:
        x, y, w, h = crop
        vf.append(f"crop={w}:{h}:{x}:{y}")
    if kind == "gif":
        vf += [f"fps={gif_fps}"]
        if gif_w:
            vf.append(f"scale='min({gif_w},iw)':-1:flags=lanczos")
        f = ",".join(vf) + ",split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a"
        a += ["-vf", f, "-loop", "0", str(out)]
    else:
        if vf:
            a += ["-vf", ",".join(vf)]
        a += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
        a += ["-an"] if (mute or not has_audio) else ["-c:a", "aac", "-b:a", "192k"]
        a += ["-movflags", "+faststart", str(out)]
    return a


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
    out_dir = Path(a.out_dir or folder_for(st, a.boss))
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "_".join(x for x in (safe(a.boss), safe(a.name)) if x) or "clip"
    outs = []
    for kind in (["mp4"] + (["gif"] if a.gif else [])):
        out = next_name(out_dir, stem, kind, numbered=not safe(a.name))
        r = subprocess.run([ff, *export_args(src, t0, min(dur, info["dur"] - t0 if info["dur"] else dur), crop, out,
                                             kind, a.mute, info["audio"], st["gif_fps"], st["gif_w"])])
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
from PyQt6.QtGui import (QAction, QBrush, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QMovie,  # noqa: E402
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
        self.setMinimumSize(560, 315)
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

    def __init__(self, owner):
        super().__init__()
        self.setObjectName("panel")
        self.owner = owner
        self.folder = ""
        self.meta = {}
        self.queue = []
        self.cur = None
        self.setMinimumWidth(320)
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
        self.list.currentItemChanged.connect(lambda it, _p: it and self.play(it.data(Qt.ItemDataRole.UserRole)))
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
        self.mp.playbackStateChanged.connect(
            lambda st: self.b_pp.setIcon(icon("pause" if st == QMediaPlayer.PlaybackState.PlayingState else "play", TEXT, 18)))
        self.movie = None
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
                    self.list.setCurrentRow(i)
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
        if not self.queue:
            return
        it, f = self.queue.pop(0)
        try:
            k = self.key(f)
            tdir = CACHE / "thumbs"
            tdir.mkdir(parents=True, exist_ok=True)
            tp = tdir / (hashlib.md5(k.encode("utf-8")).hexdigest() + ".jpg")
            dur = 0.0
            ff = self.owner.ff
            if ff:
                r = subprocess.run([ff, "-hide_banner", "-y", "-ss", "0.3", "-i", str(f), "-frames:v", "1",
                                    "-vf", f"scale={self.TW * 2}:{self.TH * 2}:force_original_aspect_ratio=decrease,"
                                           f"pad={self.TW * 2}:{self.TH * 2}:(ow-iw)/2:(oh-ih)/2:color=0x0b0c0e", str(tp)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NOWIN)
                m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
                if m:
                    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            self.meta[k] = (str(tp) if tp.exists() else "", dur)
            if tp.exists():
                it.setIcon(QIcon(str(tp)))
            it.setText(self.item_text(f))
        except (OSError, RuntimeError):
            pass
        QTimer.singleShot(0, self.next_thumb)

    def stop(self):
        self.mp.stop()
        if self.movie:
            self.movie.stop()

    def play(self, path):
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
            self.b_pp.setIcon(icon("pause", TEXT, 18))
        else:
            self.movie = None
            self.gif.clear()
            self.vw.clear()
            self.stack.setCurrentWidget(self.vw)
            self.mp.setSource(QUrl.fromLocalFile(path))
            self.mp.play()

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
        img = f.toImage()
        if not img.isNull():
            self.vw.setPixmap(QPixmap.fromImage(img).scaled(self.stack.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                            Qt.TransformationMode.SmoothTransformation))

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


SHORTCUTS = [("Space / K", "재생 · 정지"), ("J / L", "1초 뒤로 · 앞으로"), ("← / →", "1프레임"), ("Shift + ← / →", "1초"),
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
        self.sp_len.setToolTip("시작부터 불러올 분량. 전체 = 영상 전체 (긴 영상은 구간만 불러오면 빠름)")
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
        self.lb_now = lab("0:00.00", "tc")
        self.lb_now.setMinimumWidth(92)
        TP.addWidget(self.lb_now)
        self.lb_dur = lab("/ 0:00.00", "tcs")
        self.lb_dur.setMinimumWidth(78)
        TP.addWidget(self.lb_dur)
        TP.addStretch(1)
        TP.addWidget(tbtn("to_in", lambda: self.seek_to(self.tl.a), "시작으로 (Shift+I)"))
        for ico_, ms, tip in (("back", -1000, "1초 뒤로 (J · Shift+←)"), ("frame_prev", -1, "1프레임 뒤로 (←)")):
            b = tbtn(ico_, lambda _=False, m=ms: self.step(m), tip)
            b.setAutoRepeat(True)
            TP.addWidget(b)
        TP.addSpacing(4)
        self.b_play = tbtn("play", self.toggle_play, "재생 · 정지 (Space)", size=18, color="white")
        self.b_play.setObjectName("play")
        self.b_play.setFixedSize(34, 34)
        TP.addWidget(self.b_play)
        TP.addSpacing(4)
        for ico_, ms, tip in (("frame_next", 1, "1프레임 앞으로 (→)"), ("fwd", 1000, "1초 앞으로 (L · Shift+→)")):
            b = tbtn(ico_, lambda _=False, m=ms: self.step(m), tip)
            b.setAutoRepeat(True)
            TP.addWidget(b)
        TP.addWidget(tbtn("to_out", lambda: self.seek_to(self.tl.b), "끝으로 (Shift+O)"))
        TP.addStretch(1)
        self.chk_loop = tbtn("loop", None, "구간 반복 (R)", checkable=True)
        self.chk_loop.setChecked(bool(self.st["loop"]))
        TP.addWidget(self.chk_loop)
        self.chk_snd = tbtn("sound" if self.st["preview_sound"] else "mute", self.sound_toggled, "미리보기 소리", checkable=True)
        self.chk_snd.setChecked(bool(self.st["preview_sound"]))
        TP.addWidget(self.chk_snd)
        TP.addSpacing(6)
        TP.addWidget(btn("구간 맞춤", lambda: self.tl.fit_range(), "타임라인을 구간에 맞춤 (F)"))
        TP.addWidget(btn("전체", lambda: self.tl.fit_all(), "타임라인 전체 보기 (Shift+F)"))
        VP.addLayout(TP)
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
        for w in (self.chk_mute, self.chk_copy):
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
        F.setContentsMargins(16, 8, 16, 14)
        F.setSpacing(8)
        F.addWidget(self.b_mp4)
        F.addWidget(self.b_gif)
        O.addLayout(F)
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
        self.prog = QProgressBar()
        self.prog.setTextVisible(False)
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
        self.resize(1560, 940)
        self.setMinimumSize(1180, 760)
        self.split.setSizes([1200, 330, 0])
        for sig in (self.chk_mute.toggled, self.chk_copy.toggled, self.chk_loop.toggled, self.sp_fps.valueChanged,
                    self.cb_gw.currentTextChanged, self.cb_h.currentTextChanged):
            sig.connect(self.save_opts)
        if self.st["show_clips"]:
            QTimer.singleShot(0, lambda: self.clips.show_panel(True))
        self.update_cache_label()
        self.update_ytdlp_label()
        if FROZEN and not self.st.get("cache_dir"):
            QTimer.singleShot(400, self.first_run_cache)
        QTimer.singleShot(2500, self.auto_update_ytdlp)
        if preset:
            QTimer.singleShot(200, lambda: self.apply_preset(preset))

    def save_opts(self, *_):
        """옵션은 바꾸는 즉시 기억"""
        gw = self.cb_gw.currentText()
        self.st.update(mute=self.chk_mute.isChecked(), copy_clip=self.chk_copy.isChecked(),
                       loop=self.chk_loop.isChecked(), gif_fps=self.sp_fps.value(),
                       gif_w=int(gw) if gw.isdigit() else 0, height=self.cb_h.currentText())
        save_settings(self.st)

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

    def busy(self, label):
        self.busy_label, self.busy_t0, self.busy_pct = label, time.time(), None
        self.busy_timer.start(400)
        self.b_get.setEnabled(False)
        self.set_enabled_edit(False)
        self.prog.setRange(0, 0)
        self.prog.show()
        self.b_cancel.show()
        self.busy_tick()

    def idle(self):
        self.busy_timer.stop()
        self.b_get.setEnabled(True)
        self.prog.hide()
        self.b_cancel.hide()
        self.set_enabled_edit(bool(self.src))
        if hasattr(self, "lb_cache"):
            self.update_cache_label()

    def busy_tick(self):
        if self.busy_pct is not None:
            self.prog.setRange(0, 100)
            self.prog.setValue(int(self.busy_pct))
        self.status.setText(f"{self.busy_label}  ·  {time.time() - self.busy_t0:.0f}초")
        self.status.setStyleSheet(f"color:{TEXT};")

    def cancel(self):
        if self.proc:
            p = self.proc
            self.proc = None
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
        if lj and lj[0] == url and lj[1] == self.chk_snd.isChecked() and time.time() - lj[2] < 1800:
            return self.stream_ready(0, url, lj[3])        # 방금 정보를 받은 같은 영상이면 다시 묻지 않음
        js, jsargs = js_runtime()
        fmt = ("18/b[height<=480][acodec!=none][vcodec!=none][protocol^=http]" if self.chk_snd.isChecked() else
               "bv*[height<=720][vcodec^=avc1][protocol^=http]/b[height<=720][protocol^=http]/18/b")
        self.run_ytdlp(["--no-playlist", "--no-warnings", "-j", "-f", fmt, *jsargs, url],
                       "스트리밍 준비 중", lambda code: self.stream_ready(code, url))

    def run_ytdlp(self, args, label, on_done):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.dl_output)
        self.dl_tail, self.dl_lines = [], []

        def fin(code, _s):
            self.proc = None
            self.idle()
            on_done(code)
        self.proc.finished.connect(fin)
        self.busy(label)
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
        """주소를 붙여넣으면 t= 값을 시작 칸에 (없으면 0)"""
        t = url_time(text.strip()) if is_url(text.strip()) else None
        if is_url(text.strip()):
            self.ed_start.setText(fmt_t(t).removesuffix(".00") if t else "0")

    def stream_ready(self, code, url, j=None):
        for line in ([] if j else self.dl_lines):
            try:
                j = json.loads(line)
                break
            except ValueError:
                pass
        if code != 0 or not j:
            return self.dl_fail(code, "스트리밍 준비")
        self.last_j = (url, self.chk_snd.isChecked(), time.time(), j)
        _u, start, length = getattr(self, "load_req", (url, 0.0, 0))
        dur = float(j.get("duration") or 0)
        if dur and start >= dur:
            self.ed_start.setFocus()
            return self.set_status(f"시작 시간이 영상 길이({fmt_t(dur)})보다 깁니다", "warn")
        if length > 0:
            return self.load_section(url, j, start, min(start + length, dur) if dur else start + length)
        if dur > LONG_VIDEO and not self.ask_full_load(dur, start):
            return
        if start > 0 and self.pending is None:
            self.pending = (start, None)
        furl = j.get("url") or next((f.get("url") for f in (j.get("requested_formats") or []) if f.get("url")), None)
        if not furl:
            return self.fallback_preview(url)
        self.src_maxh = max([int(f.get("height") or 0) for f in (j.get("formats") or [])] + [int(j.get("height") or 0)])
        self.q_reason = "미리보기 소리 켬 → 소리 있는 저화질 스트림" if self.chk_snd.isChecked() else "이 영상은 고화질 스트림을 바로 열 수 없음"
        info = {"w": int(j.get("width") or 1280), "h": int(j.get("height") or 720), "dur": float(j.get("duration") or 0),
                "fps": float(j.get("fps") or 30), "audio": True}
        self.fell_back = False
        self.start_media("stream", url, QUrl(furl), info, j.get("title") or video_id(url) or url)
        QTimer.singleShot(15000, lambda u=url: self.stream_watchdog(u))

    def ask_full_load(self, dur, start):
        """5분 넘는 영상을 전체로 열려 할 때: 경고하고 시작·길이 입력으로 안내. 전체로 열면 True"""
        box = QMessageBox(self)
        box.setWindowTitle("긴 영상")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"{fmt_t(dur).split('.')[0]} 길이의 영상입니다. 전체를 불러오면 오래 걸릴 수 있어요.")
        box.setInformativeText("· 한두 장면만 필요하면  →  구간만: 위쪽 [시작]·[길이]를 정하고 다시 열기\n"
                               "· 여러 장면을 자를 거면  →  전체: 한 번만 기다리면 계속 자를 수 있어요")
        part = box.addButton("구간만 불러오기", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("전체 불러오기", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(part)
        box.exec()
        if box.clickedButton() is not part:
            return True
        if self.sp_len.value() == 0:
            self.sp_len.setValue(60)
        self.flash_load_fields()
        self.set_status("시작·길이를 확인하고 [열기]", "warn")
        return False

    def flash_load_fields(self):
        hl = f"border: 2px solid {C_WARN};"
        for w in (self.ed_start, self.sp_len):
            w.setStyleSheet(hl)
        self.ed_start.setFocus()
        self.ed_start.selectAll()
        QTimer.singleShot(4000, lambda: [w.setStyleSheet("") for w in (self.ed_start, self.sp_len)])

    def load_section(self, url, j, s, e):
        """긴 영상: 시작~끝 구간만 720p로 받아 미리보기 (타임라인·IN/OUT은 원본 시간 기준, 내보내기는 저장 화질로 다시 받음)"""
        CACHE.mkdir(parents=True, exist_ok=True)
        key = cache_key(url, s, e, "p720")
        out = CACHE / f"{key}.mp4"
        title = j.get("title") or video_id(url) or url
        self.src_maxh = max([int(f.get("height") or 0) for f in (j.get("formats") or [])] + [int(j.get("height") or 0)])

        def go(code=0):
            if not out.exists():
                return self.dl_fail(code, "구간 불러오기")
            info = probe(self.ff, out)
            self.q_reason = f"{fmt_t(s)} – {fmt_t(e)} 구간만 불러옴"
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
        self.run_ytdlp(ytdlp_args(url, s, e, 720, CACHE / f"{key}.%(ext)s", self.ffdir, jsargs),
                       f"구간 불러오는 중  {fmt_t(s)} – {fmt_t(e)}", go)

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
                       "스트리밍이 막혀 360p 미리보기를 받는 중", go)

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

    def start_media(self, mode, src, media, info, title, badge=None, crop=None, offset=0.0):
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
            self.player.setSource(media)
            self.player.setPosition(a)
            self.player.pause()
        is_http = media.scheme().startswith("http")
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
            self.lb_q.setObjectName("qwarn")
            self.lb_q.setText(f"⚠ 미리보기 {ph}p (저화질)  ·  저장은 {target}p로 받습니다")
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
    def on_frame(self, frame):
        img = frame.toImage()
        if not img.isNull():
            self.got_frame = True
            self.view.show_image(img)

    def on_error(self, _e, msg):
        if self.mode == "stream" and not self.fell_back:
            return self.fallback_preview(self.src)
        self.set_status("재생 오류: " + msg, "err")

    def on_pos(self, pos):
        self.tl.pos = pos
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if playing and not self.tl.drag:
            self.tl.follow()
        self.tl.update()
        self.lb_now.setText(fmt_t(self.offset + pos / 1000))
        if playing and self.chk_loop.isChecked() and pos >= self.tl.b:
            self.player.setPosition(self.tl.a)

    def on_dur(self, d):
        if d > 0 and abs(d - self.tl.dur) > 500 and not self.info.get("dur"):
            self.tl.set_dur(d)

    def on_state(self, s):
        playing = s == QMediaPlayer.PlaybackState.PlayingState
        self.b_play.setIcon(icon("pause" if playing else "play", "white", 20))

    def on_media(self, s):
        if s in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia) and self.seek_on_load is not None:
            self.player.setPosition(self.seek_on_load)
            self.seek_on_load = None
        elif s == QMediaPlayer.MediaStatus.InvalidMedia and self.mode == "stream" and not self.fell_back:
            self.fallback_preview(self.src)
        if s == QMediaPlayer.MediaStatus.EndOfMedia and self.chk_loop.isChecked():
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
        self.player.play()

    def step(self, ms):
        if not self.player or not self.src:
            return
        if abs(ms) == 1:
            ms = ms * 1000 / (self.info.get("fps") or 30)
            self.player.pause()
        self.seek_to(int(self.player.position() + ms))

    def seek_to(self, ms):
        if self.player and self.src:
            ms = int(min(max(ms, 0), self.tl.dur))
            self.player.setPosition(ms)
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
        args = export_args(src, t0, dur, crop, out, job["kind"], job["mute"], info["audio"], job["fps"], job["gw"])
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.finished.connect(lambda code, _s: self.export_done(code, out, job))
        self.busy(f"{job['kind'].upper()} 만드는 중  →  {out.name}")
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
        elif k == Qt.Key.Key_Left:
            self.step(-1000 if shift else -1)
        elif k == Qt.Key.Key_Right:
            self.step(1000 if shift else 1)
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
        preset = {"url": a.url, "file": a.file, "s": parse_t(a.start), "e": parse_t(a.end), "boss": a.boss, "name": a.name}
    win = VideoEditor(preset)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
