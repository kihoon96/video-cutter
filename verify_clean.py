# -*- coding: utf-8 -*-
"""VideoCutter 단독 실행판이 '윈도우만 있는 PC'에서 도는지 검증.  py -3 verify_clean.py
1) 정적: dist 안 모든 exe/dll/pyd의 가져오기(import) DLL을 재귀로 따라가며, 묶음 안에도 Windows 기본에도 없는 DLL을 찾음
2) 실행: PATH·파이썬·node 등을 지운 빈 환경 + 새 LOCALAPPDATA로 exe 실행 (yt-dlp, 구간 받기+자르기, GUI), GUI가 실제로 불러온 DLL이 묶음/Windows 밖에서 왔는지 확인
3) Windows Sandbox(깨끗한 윈도우)가 켜져 있으면 그 안에서도 같은 실행 점검
결과: _build\\verify_report.txt
"""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
B = HERE / "_build"
PY = B / "venv" / "Scripts" / "python.exe"
APP = HERE / "_build" / "onedir" / "VideoCutter"   # 1파일 exe와 같은 내용을 폴더로 푼 것 (정적 검사용)
ONEFILE = HERE / "dist" / "VideoCutter.exe"          # 실제 배포본
URL = "https://www.youtube.com/watch?v=qli7Kb6mIno"   # 점검용: 몬헌 와일즈 리오레우스 moveset
WIN = Path(os.environ.get("SystemRoot", r"C:\Windows"))
SYS32 = WIN / "System32"
REPORT = []
FAIL = []


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    REPORT.append(s)


def bad(msg):
    FAIL.append(msg)
    log("  ✗", msg)


# 깨끗한 윈도우에는 없는(VC++ 재배포 패키지·개발 도구 등이 깔아야 생기는) DLL
NONBASE_PREFIX = ("vcruntime", "msvcp", "concrt", "vcomp", "vccorlib", "msvcr1", "msvcr7", "msvcr8", "msvcr9",
                  "ucrtbased", "python", "libssl", "libcrypto", "libffi", "sqlite3", "qt6", "libgcc", "libstdc",
                  "libwinpthread", "avcodec", "avformat", "avutil", "swscale", "swresample", "node")


BASE_OK = {"msvcp_win.dll", "msvcrt.dll", "ucrtbase.dll"}   # 이름은 비슷하지만 Windows 10+ 기본 파일


def nonbase(name):
    name = name.lower()
    return name not in BASE_OK and name.startswith(NONBASE_PREFIX)


# ---------------------------------------------------------------- 1) 정적 의존성
def static_scan():
    log("\n==== 1) 정적 의존성 (재귀)")
    import pefile
    pes = [f for f in APP.rglob("*") if f.suffix.lower() in (".exe", ".dll", ".pyd") and f.is_file()]
    bundled = {}
    for f in pes:
        bundled.setdefault(f.name.lower(), []).append(f)
    log(f"  묶음 안 PE 파일 {len(pes)}개")
    seen, missing, nonbase_sys, from_sys = set(), {}, {}, set()
    queue = list(pes)
    while queue:
        f = queue.pop()
        if f in seen:
            continue
        seen.add(f)
        try:
            pe = pefile.PE(str(f), fast_load=True)
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                                   pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        except Exception as e:
            log("  (읽기 실패)", f.relative_to(APP), e)
            continue
        names = []
        for attr in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            for ent in getattr(pe, attr, []) or []:
                names.append((ent.dll.decode("ascii", "replace").lower(), attr.endswith("DELAY_IMPORT")))
        pe.close()
        for n, delay in names:
            if n.startswith(("api-ms-win-", "ext-ms-")):
                continue                                   # Windows 10+ API 세트
            if n in bundled:
                for g in bundled[n]:
                    queue.append(g)
                continue
            if (SYS32 / n).exists() or (WIN / n).exists():
                if nonbase(n):
                    nonbase_sys.setdefault(n, set()).add(str(f.relative_to(APP)))
                else:
                    from_sys.add(n)
                continue
            missing.setdefault(n, set()).add((str(f.relative_to(APP)), delay))
    log(f"  Windows 기본 DLL 사용: {len(from_sys)}종")
    for n, who in sorted(nonbase_sys.items()):
        bad(f"Windows 기본이 아닌 DLL을 시스템에서 가져옴: {n}  ← {sorted(who)[:3]}")
    for n, who in sorted(missing.items()):
        delay_only = all(d for _, d in who)
        files = sorted(w for w, _ in who)[:3]
        if delay_only:
            log(f"  △ 지연 로드 DLL 없음(그 기능을 쓸 때만 필요): {n} ← {files}")
        else:
            bad(f"어디에도 없는 DLL: {n}  ← {files}")
    if not nonbase_sys and not [n for n, w in missing.items() if not all(d for _, d in w)]:
        log("  ✓ 정적 의존성 문제 없음")


# ---------------------------------------------------------------- 2) 빈 환경 실행
def clean_env(tmp):
    keep = ("SystemRoot", "SystemDrive", "windir", "USERPROFILE", "USERNAME", "COMPUTERNAME", "HOMEDRIVE", "HOMEPATH",
            "ProgramData", "PUBLIC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "OS",
            "ComSpec", "PATHEXT", "APPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = f"{SYS32};{WIN};{SYS32 / 'Wbem'};{SYS32 / 'WindowsPowerShell' / 'v1.0'}"
    env["TEMP"] = env["TMP"] = str(tmp / "temp")
    env["LOCALAPPDATA"] = str(tmp / "localappdata")   # 자동 업데이트 yt-dlp.exe 가 없는 첫 실행 상태
    (tmp / "temp").mkdir(parents=True, exist_ok=True)
    (tmp / "localappdata").mkdir(parents=True, exist_ok=True)
    # 캐시를 임시 폴더로 지정 (진짜 문서\VideoCutter Cache에 쓰지 않게) + 첫 실행 안내창 건너뛰기
    st = tmp / "localappdata" / "VideoCutter" / "settings.json"      # exe 설정 위치 = LOCALAPPDATA
    st.parent.mkdir(parents=True, exist_ok=True)
    st.write_text(json.dumps({"cache_dir": str(tmp / "cache")}), encoding="utf-8")
    return env


def runtime_test():
    log("\n==== 2) 빈 환경 실행 (PATH=Windows만, 파이썬·node·ffmpeg 안 보임, 새 LOCALAPPDATA)")
    tmp = Path(tempfile.mkdtemp(prefix="vc_clean_"))
    app = tmp / "app"
    app.mkdir()
    exe = app / "VideoCutter.exe"
    shutil.copy2(ONEFILE, exe)
    env = clean_env(tmp)
    for tool in ("python", "py", "node", "ffmpeg", "deno", "yt-dlp"):
        if shutil.which(tool, path=env["PATH"]):
            log(f"  (참고) 빈 PATH에서도 보이는 도구: {tool}")
    r = subprocess.run([str(exe), "--yt-dlp", "--version"], env=env, capture_output=True, text=True, timeout=120)
    (log if r.stdout.strip() else bad)(f"  yt-dlp 내장: {r.stdout.strip() or r.stderr[-300:]}")
    r = subprocess.run([str(exe), "--yt-dlp", "--no-warnings", "-j", "-f", "18/b", URL],
                       env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.stdout.strip().startswith("{"):
        log("  ✓ 유튜브 정보 (내장 yt-dlp + 내장 node)")
    else:
        bad("유튜브 정보 실패: " + r.stderr[-400:])
    out = tmp / "out"
    r = subprocess.run([str(exe), "--url", URL, "--start", "0:03", "--end", "0:06", "--name", "clean", "--crop", "none",
                        "--mute", "--height", "480", "--out-dir", str(out)], env=env, timeout=600)
    clips = sorted(out.glob("*.mp4")) if out.exists() else []
    if clips:
        log(f"  ✓ 구간 받기+자르기: {clips[0].name} {clips[0].stat().st_size // 1024}KB")
    else:
        bad(f"구간 받기+자르기 실패 code {r.returncode}")
    # GUI 실행 (캐시 폴더는 clean_env에서 미리 지정)
    args = [str(exe)] + (["--file", str(clips[0]), "--start", "0", "--end", "2", "--gui"] if clips else [])
    p = subprocess.Popen(args, env=env)
    time.sleep(15)
    if p.poll() is not None:
        bad(f"GUI가 15초 안에 종료됨 code {p.returncode}")
    else:
        # 1파일 exe는 바깥 실행기(압축 풀기) + 자식(실제 앱) 2개 → 자식 프로세스의 DLL을 봄
        cmd = (f"$c = Get-CimInstance Win32_Process -Filter 'ParentProcessId={p.pid}' | Select-Object -First 1; "
               f"$id = if ($c) {{ $c.ProcessId }} else {{ {p.pid} }}; (Get-Process -Id $id).Modules | ForEach-Object {{ $_.FileName }}")
        ps = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, errors="replace")
        mods = [m.strip() for m in ps.stdout.splitlines() if m.strip()]
        # 1파일 exe는 TEMP(=tmp\temp)\_MEI… 에 풀려서 실행됨 → tmp 아래 = 묶음
        outside = [m for m in mods if not (m.lower().startswith(str(tmp).lower()) or m.lower().startswith(str(WIN).lower()))]
        nb = [m for m in mods if m.lower().startswith(str(WIN).lower()) and nonbase(Path(m).name)]
        log(f"  GUI 실행 중 불러온 DLL {len(mods)}개 (묶음 {sum(m.lower().startswith(str(tmp).lower()) for m in mods)}개)")
        mm = [m for m in mods if "multimedia" in m.lower() or "ffmpeg" in m.lower() or m.lower().endswith(("avcodec-61.dll", "avformat-61.dll"))]
        log(f"  재생 관련 DLL: {[Path(m).name for m in mm][:8]}")
        for m in outside:
            # 백신·입력기·그래픽 드라이버처럼 윈도우가 넣는 것은 참고로만
            log(f"  (참고) 묶음/Windows 밖에서 들어온 DLL: {m}")
        for m in nb:
            bad(f"Windows 기본이 아닌 DLL을 시스템에서 불러옴: {m}")
        if not nb:
            log("  ✓ GUI 실행, 필요한 DLL은 모두 묶음 또는 Windows 기본에서 불러옴")
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)   # 자식까지 종료
    time.sleep(2)
    shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 3) Windows Sandbox
def sandbox_test():
    log("\n==== 3) Windows Sandbox (깨끗한 윈도우)")
    wsb = SYS32 / "WindowsSandbox.exe"
    if not wsb.exists():
        log("  - Windows Sandbox가 꺼져 있음(또는 Home 에디션). 켜려면 관리자 권한 + 재부팅 필요 → 이번엔 건너뜀")
        return
    box = B / "sandbox"
    shutil.rmtree(box, ignore_errors=True)
    (box / "out").mkdir(parents=True)
    test = r"""@echo off
robocopy C:\vc_ro C:\vc /E /NFL /NDL /NJH /NJS >nul
echo {"cache_dir":"C:\\vc_cache"} > C:\vc\video_cutter_settings.json
where python > C:\out\where_python.txt 2>&1
where node > C:\out\where_node.txt 2>&1
C:\vc\VideoCutter.exe --yt-dlp --version > C:\out\ytdlp_version.txt 2>&1
C:\vc\VideoCutter.exe --yt-dlp --no-warnings -j -f 18/b %URL% > C:\out\info.json 2> C:\out\info_err.txt
C:\vc\VideoCutter.exe --url %URL% --start 0:03 --end 0:06 --name sandbox --crop none --mute --height 480 --out-dir C:\out\clips
start "" C:\vc\VideoCutter.exe --file C:\out\clips\sandbox.mp4 --start 0 --end 2 --gui
timeout /t 20 /nobreak >nul
tasklist /fi "imagename eq VideoCutter.exe" > C:\out\gui_tasklist.txt
powershell -NoProfile -Command "(Get-Process VideoCutter -ErrorAction SilentlyContinue | Select-Object -First 1).Modules | %% { $_.FileName }" > C:\out\gui_modules.txt
echo done > C:\out\done.txt
""".replace("%URL%", URL)
    (box / "out" / "test.cmd").write_text(test, encoding="ascii")
    cfg = f"""<Configuration>
  <Networking>Enable</Networking>
  <MappedFolders>
    <MappedFolder><HostFolder>{ONEFILE.parent}</HostFolder><SandboxFolder>C:\\vc_ro</SandboxFolder><ReadOnly>true</ReadOnly></MappedFolder>
    <MappedFolder><HostFolder>{box / 'out'}</HostFolder><SandboxFolder>C:\\out</SandboxFolder><ReadOnly>false</ReadOnly></MappedFolder>
  </MappedFolders>
  <LogonCommand><Command>cmd /c C:\\out\\test.cmd</Command></LogonCommand>
</Configuration>"""
    (box / "vc_test.wsb").write_text(cfg, encoding="utf-8")
    subprocess.Popen(["cmd", "/c", "start", "", str(box / "vc_test.wsb")])
    t0 = time.time()
    while time.time() - t0 < 900 and not (box / "out" / "done.txt").exists():
        time.sleep(5)
    subprocess.run(["taskkill", "/f", "/im", "WindowsSandboxRemoteSession.exe"], capture_output=True)
    subprocess.run(["taskkill", "/f", "/im", "WindowsSandboxClient.exe"], capture_output=True)
    subprocess.run(["taskkill", "/f", "/im", "WindowsSandbox.exe"], capture_output=True)
    o = box / "out"
    if not (o / "done.txt").exists():
        bad("Sandbox 점검이 15분 안에 끝나지 않음")
        return
    rd = lambda n: (o / n).read_text(encoding="utf-8", errors="replace").strip() if (o / n).exists() else ""
    log("  python 위치:", rd("where_python.txt")[:120] or "-", "| node 위치:", rd("where_node.txt")[:120] or "-")
    v = rd("ytdlp_version.txt")
    (log if v and v[0].isdigit() else bad)(f"  yt-dlp 내장: {v[:80]}")
    (log if rd("info.json").startswith("{") else bad)("  유튜브 정보: " + ("OK" if rd("info.json").startswith("{") else rd("info_err.txt")[-300:]))
    clips = list((o / "clips").glob("*.mp4")) if (o / "clips").exists() else []
    (log if clips else bad)("  구간 받기+자르기: " + (f"OK {clips[0].name}" if clips else "실패"))
    alive = "VideoCutter.exe" in rd("gui_tasklist.txt")
    (log if alive else bad)("  GUI 20초 후 살아 있음: " + ("OK" if alive else "아니오"))
    mods = [m for m in rd("gui_modules.txt").splitlines() if m.strip()]
    if mods:
        nb = [m for m in mods if m.lower().startswith("c:\\windows") and nonbase(Path(m).name)]
        for m in nb:
            bad(f"Sandbox: Windows 기본이 아닌 DLL을 시스템에서 불러옴: {m}")
        log(f"  GUI가 불러온 DLL {len(mods)}개, 시스템의 비기본 DLL {len(nb)}개")


if __name__ == "__main__":
    if PY.exists() and Path(sys.executable).resolve() != PY.resolve():
        # 빌드용 venv 파이썬으로 다시 실행 (pefile은 venv에만 설치)
        subprocess.run([str(PY), "-m", "pip", "install", "-q", "pefile"], check=True)
        sys.exit(subprocess.run([str(PY), __file__]).returncode)
    if not ONEFILE.exists() or not (APP / "VideoCutter.exe").exists():
        sys.exit("dist\\VideoCutter.exe 또는 _build\\onedir 없음 → 먼저 build_exe.py")
    static_scan()
    runtime_test()
    sandbox_test()
    log("\n==== 결론: " + ("문제 없음" if not FAIL else f"문제 {len(FAIL)}건"))
    for f in FAIL:
        log(" -", f)
    (B / "verify_report.txt").write_text("\n".join(REPORT), encoding="utf-8")
