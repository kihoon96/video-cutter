# Video Cutter

유튜브 링크나 로컬 영상에서 원하는 구간을 미리보기로 정확히 잡고, 크롭해서 MP4/GIF 클립으로 바로 저장하는 데스크톱 툴입니다.
보스 패턴 레퍼런스 클립을 빠르게 모으려고 만들었습니다.

![화면](docs/screen.png)

## 주요 기능
- **유튜브 스트리밍 미리보기**: 영상을 통째로 받지 않고 바로 재생(최대 720p). 내보낼 때만 고른 구간을 저장 화질(1080/720/480p)로 받아 자름. 주소에 `t=`가 있으면 그 지점부터.
- **빠른 로드**: 주소를 붙여넣는 순간 정보를 미리 확인하고, 360p 스트림으로 바로 미리보기(영상 길이와 무관). [시작]·[길이]로 처음 IN/OUT 지정(`t=`는 시작 칸에 자동 입력). 스트리밍이 막히면 재시도 후 [시작] 근처만 받기.
- **구간 편집**: 줌 타임라인(휠 확대, Shift+휠 이동), IN/OUT 손잡이, 구간 반복 재생, 유튜브식 이동(←/→ 5초, , . 1프레임), 왼쪽 아래 시간칸에 1:23 입력 → 그 지점 + 주변 구간. 단축키 J/K/L, I/O, R, F, T.
- **크롭**: 화면 위에서 드래그로 영역 지정, 마지막 크롭 기억. 레터박스 영상도 정확히 처리.
- **저장**: 저장 창 없이 바로 MP4/GIF로 저장 + 클립보드에 파일 복사(팀즈·노션에 Ctrl+V). 보스별 저장 폴더 기억, 자동 파일 이름(`보스_메모.mp4`, 메모가 없으면 `보스_01.mp4`).
- **속도 배율**: x0.5처럼 느리게/빠르게 내보내기(MP4·GIF, 소리도 같은 배율). '배율표시'를 켜면 좌상단에 `x0.5 Speed`를 크고 흰 글씨로(미리보기에도 표시).
- **저장된 클립 패널**: 저장 폴더의 클립 목록·썸네일·재생, 클립을 편집 소스로 다시 불러오기.
- **캐시**: 3일 지난 캐시는 실행할 때 자동 삭제, 화면에서 크기 확인·비우기·폴더 변경.
- **옵션 기억**: MP4 소리 빼기(기본 켬), GIF fps/폭, 저장 화질, 반복, 패널 열림 등.

자세한 사용법: [사용법.txt](사용법.txt)

## 실행 방법

### 1) 단독 실행판 (설치 없음)
`VideoCutter.exe` 파일 하나만 실행하면 됩니다. Python·ffmpeg·node·yt-dlp가 모두 안에 들어 있습니다.
- 실행할 때마다 내부 파일을 임시 폴더에 풀어서 시작에 약 3초 걸립니다.
- exe 옆에는 파일을 만들지 않습니다. 설정은 `%LOCALAPPDATA%\VideoCutter\settings.json`, 캐시는 기본 `문서\VideoCutter Cache`.
- yt-dlp는 하루 한 번 최신 공식 버전으로 자동 업데이트됩니다.
- 서명 없는 exe라 처음 실행할 때 Windows 보안 경고가 뜰 수 있습니다(추가 정보 → 실행).

exe는 GitHub 파일 크기 제한(100MB)을 넘어 저장소에는 넣지 않습니다. 아래 방법으로 직접 빌드하거나 Releases에서 받으세요.

### 2) 파이썬으로 실행
```
py -3 -m pip install -r requirements.txt
Video_Cutter.bat          (창이 안 뜨면 Video_Cutter_오류확인.bat)
```
유튜브를 쓰려면 JS 런타임(Node 22+ 또는 Deno)이 필요합니다.

### CLI
```
py -3 Video_Cutter.py --url "https://youtu.be/ID" --start 1:23.5 --end 1:29 --boss 보스 --name 메모 [--gif] [--crop last|none|x,y,w,h] [--mute] [--height 1080] [--speed 0.5 [--speed-label]]
py -3 Video_Cutter.py --url ... --start ... --end ... --gui     (그 구간을 잡아 둔 채 GUI 열기)
```

## 단독 실행판 빌드 (Windows)
```
py -3 build_exe.py        → dist\VideoCutter.exe
py -3 verify_clean.py     → _build\verify_report.txt
```
- `build_exe.py`: `_build\venv`에 PyInstaller를 설치하고 1파일 exe로 묶습니다. ffmpeg(imageio-ffmpeg)와 PC의 node.exe를 함께 넣고, Qt 번역·소프트웨어 OpenGL은 뺍니다. 빌드 뒤 yt-dlp·유튜브 정보·구간 자르기·시작 시간을 점검합니다(점검은 임시 LOCALAPPDATA 사용).
- `verify_clean.py`: (1) 안에 든 exe/dll/pyd의 DLL 의존성을 재귀로 따라가 묶음 밖·Windows 기본 밖 의존이 없는지, (2) PATH를 Windows만 남긴 빈 환경에서 실제 실행, (3) Windows Sandbox가 켜져 있으면 깨끗한 Windows 안에서 실행해 봅니다.

빌드 PC 요구: Python 3.12+(3.14에서 확인), PyQt6, yt-dlp[default], yt-dlp-ejs, imageio-ffmpeg, Node 22+.

## 구성
| 파일 | 설명 |
|---|---|
| `Video_Cutter.py` | 앱 전체(GUI·CLI·exe 하위 모드) |
| `build_exe.py` | 1파일 exe 빌드 + 점검 |
| `verify_clean.py` | 깨끗한 Windows 기준 의존성·실행 검증 |
| `app.ico` | 앱 아이콘 |
| `Video_Cutter.bat`, `Video_Cutter_오류확인.bat` | 파이썬 실행용 |
| `사용법.txt` | 사용법 |
