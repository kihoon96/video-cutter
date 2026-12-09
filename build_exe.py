# -*- coding: utf-8 -*-
"""Video Cutter 단독 실행판 빌드 + 점검.  py -3 build_exe.py
결과: dist\\VideoCutter.exe (파일 1개, 설치·의존성 없음)
      _build\\onedir\\VideoCutter\\ (같은 내용을 폴더로 푼 것: 의존성 정적 검사용)
"""
import ctypes, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
B = HERE / "_build"
VENV = B / "venv"
PY = VENV / "Scripts" / "python.exe"
DIST = HERE / "dist"
EXE = DIST / "VideoCutter.exe"
ONEDIR = B / "onedir"
URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"

SPEC = r'''# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules
MODE = os.environ["VC_MODE"]
d, b, h = collect_all("yt_dlp_ejs")
a = Analysis([r"{script}"], binaries=b + [(r"{ff}", "bin"), (r"{node}", "bin")], datas=d + [(r"{ico}", ".")],
             hiddenimports=h + ["yt_dlp"] + collect_submodules("yt_dlp"),
             excludes=["tkinter", "imageio_ffmpeg", "PyQt6.QtWebEngineCore", "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.QtPdf"])

def keep(t):
    n = t[0].replace("\\", "/").lower()
    return "/translations/" not in n and not n.endswith("opengl32sw.dll")   # Qt 번역·소프트웨어 OpenGL(이 앱은 안 씀)

a.binaries = [x for x in a.binaries if keep(x)]
a.datas = [x for x in a.datas if keep(x)]
pyz = PYZ(a.pure)
if MODE == "onefile":
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="VideoCutter", console=False, upx=False, icon=r"{ico}")
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VideoCutter", console=False, upx=False, icon=r"{ico}")
    coll = COLLECT(exe, a.binaries, a.datas, name="VideoCutter", upx=False)
'''


def run(cmd, **kw):
    print(">", " ".join(map(str, cmd)), flush=True)
    return subprocess.run([str(c) for c in cmd], **kw)


def step(t):
    print("\n==== " + t, flush=True)


def wait_window(title, timeout=120):
    user32 = ctypes.windll.user32
    t0 = time.time()
    while time.time() - t0 < timeout:
        h = user32.FindWindowW(None, title)
        if h and user32.IsWindowVisible(h):
            return time.time() - t0, h
        time.sleep(0.1)
    return None, 0


step("1. 빌드 환경")
B.mkdir(exist_ok=True)
if not PY.exists():
    run([sys.executable, "-m", "venv", "--system-site-packages", VENV], check=True)
run([PY, "-m", "pip", "install", "-q", "-U", "pyinstaller"], check=True)
import imageio_ffmpeg
ff = Path(imageio_ffmpeg.get_ffmpeg_exe())
node = shutil.which("node")
if not node:
    sys.exit("node 없음")
bin_dir = B / "bin"
shutil.rmtree(bin_dir, ignore_errors=True)
bin_dir.mkdir()
shutil.copy2(ff, bin_dir / "ffmpeg.exe")
shutil.copy2(node, bin_dir / "node.exe")
spec = B / "VideoCutter.spec"
spec.write_text(SPEC.format(script=HERE / "Video_Cutter.py", ff=bin_dir / "ffmpeg.exe", node=bin_dir / "node.exe",
                            ico=HERE / "app.ico"),
                encoding="utf-8")

step("2. PyInstaller (1파일 + 검사용 폴더판)")
for mode, dist in (("onefile", DIST), ("onedir", ONEDIR)):
    env = dict(os.environ, VC_MODE=mode)
    r = run([PY, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", dist, "--workpath", B / f"work_{mode}", spec],
            env=env)
    if r.returncode:
        sys.exit(f"{mode} 빌드 실패")
for old in (DIST / "VideoCutter", HERE / "VideoCutter_portable.zip"):      # 이전 폴더판·zip 정리
    shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
if not EXE.exists():
    sys.exit("빌드 실패")

step("3. 점검 (exe 1파일을 임시 폴더에 복사해서)")
ok = {}
tmp = Path(tempfile.mkdtemp(prefix="vc_build_"))
exe = tmp / "VideoCutter.exe"
shutil.copy2(EXE, exe)
# 점검용 실행은 진짜 사용자 설정(%LOCALAPPDATA%\VideoCutter)을 건드리지 않게 임시 LOCALAPPDATA 사용
TENV = dict(os.environ, LOCALAPPDATA=str(tmp / "localappdata"))
(tmp / "localappdata").mkdir()
r = run([exe, "--yt-dlp", "--version"], capture_output=True, text=True, timeout=180, env=TENV)
ok["yt-dlp 내장"] = r.stdout.strip() or r.stderr[-300:]
r = run([exe, "--yt-dlp", "--no-warnings", "-j", "-f", "18/b", URL], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300, env=TENV)
try:
    j = json.loads(r.stdout.strip().splitlines()[-1])
    ok["유튜브 정보(내장 node)"] = f"OK {j.get('title')} {j.get('height')}p"
except Exception:
    ok["유튜브 정보(내장 node)"] = "실패 " + r.stderr[-500:]
out = tmp / "out"
r = run([exe, "--url", URL, "--start", "0:03", "--end", "0:06", "--name", "빌드확인", "--crop", "none",
         "--mute", "--height", "480", "--out-dir", out], timeout=600, env=TENV)
clips = sorted(out.glob("*.mp4")) if out.exists() else []
ok["CLI 구간 받기+자르기"] = f"OK {clips[0].name} {clips[0].stat().st_size // 1024}KB" if clips else f"실패 code {r.returncode}"

# 시작 시간: 실행 → 창이 보일 때까지 (1파일은 실행할 때마다 임시 폴더에 풀기 때문에 이 시간이 늘어남)
_st = tmp / "localappdata" / "VideoCutter" / "settings.json"
_st.parent.mkdir(parents=True, exist_ok=True)
_d = json.loads(_st.read_text(encoding="utf-8")) if _st.exists() else {}
_d["cache_dir"] = str(tmp / "cache")                                   # 첫 실행 안내창 건너뛰기
_st.write_text(json.dumps(_d), encoding="utf-8")
times = []
t_start = time.time()
for i in range(3):
    p = subprocess.Popen([str(exe)], env=TENV)
    t, h = wait_window("Video Cutter")
    times.append(t)
    time.sleep(2)
    alive = p.poll() is None
    if h:
        ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)      # WM_CLOSE (정상 종료 → 임시 폴더 정리)
    try:
        p.wait(15)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    while ctypes.windll.user32.FindWindowW(None, "Video Cutter"):   # 다음 회차 전에 창이 확실히 사라질 때까지
        time.sleep(0.2)
    ok[f"시작 시간 {i + 1}회차"] = (f"{t:.1f}초" if t else "창 안 뜸") + ("" if alive else " (바로 종료됨)")
    time.sleep(2)
leftover = [d for d in Path(tempfile.gettempdir()).glob("_MEI*") if d.is_dir() and d.stat().st_mtime > t_start]
ok["창 닫은 뒤 남은 임시 폴더(이번 점검분)"] = f"{len(leftover)}개"
extra = [f.name for f in tmp.iterdir() if f.name not in ("VideoCutter.exe", "out", "cache", "localappdata")]
ok["exe 옆에 생긴 파일"] = ", ".join(extra) if extra else "없음 OK"
shutil.rmtree(tmp, ignore_errors=True)

size = EXE.stat().st_size
odsize = sum(f.stat().st_size for f in (ONEDIR / "VideoCutter").rglob("*") if f.is_file())
ok["exe"] = f"{EXE}  {size / 1048576:.0f}MB (풀면 {odsize / 1048576:.0f}MB)"
print("\n==== 결과")
for k, v in ok.items():
    print(f"{k}: {v}")
